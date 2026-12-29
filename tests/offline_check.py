#!/usr/bin/env python3
"""Offline checks for UnderVolta guard/injector/systemd/install.

No GPU, no root, no stress commands. Run from the repo root:

    python3 tests/offline_check.py

On Linux it also syntax-checks shell scripts with bash and runs injector /
deadman / install.sh --dry-run / --help paths. On hosts without bash those
shell checks are skipped (reported as SKIP).
"""
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
GUARD = SCRIPTS / "v100-guard.py"
DEADMAN = SCRIPTS / "v100-deadman.py"
INJECTOR = SCRIPTS / "v100-vfe-undervolt.sh"
FANMAX = SCRIPTS / "v100-fan-max.sh"
CONF_EX = SCRIPTS / "undervolt.conf.example"
INSTALL = ROOT / "install.sh"
MANIFEST = ROOT / "payloads" / "manifest.tsv"
UNITS = [
    SCRIPTS / "v100-vfe-undervolt.service",
    SCRIPTS / "systemd" / "v100-dual-protection.service",
    SCRIPTS / "systemd" / "v100-dual-health.service",
    SCRIPTS / "systemd" / "v100-deadman.service",
    SCRIPTS / "systemd" / "v100-deadman.timer",
]
OWNED_TEXT = [
    GUARD, DEADMAN, INJECTOR, FANMAX, CONF_EX, INSTALL, MANIFEST,
] + UNITS + [Path(__file__).resolve()]

failures = []
checks = 0


def check(name, cond, detail=""):
    global checks
    checks += 1
    if cond:
        print("PASS: %s" % name)
    else:
        print("FAIL: %s%s" % (name, (" -- " + detail) if detail else ""))
        failures.append(name)


def load_module(name, path, env=None):
    old = dict(os.environ)
    if env:
        os.environ.update(env)
    try:
        spec = importlib.util.spec_from_file_location(name, str(path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        os.environ.clear()
        os.environ.update(old)


def test_ascii_lf():
    for p in OWNED_TEXT:
        data = p.read_bytes()
        check("%s ASCII only" % p.relative_to(ROOT), all(b < 128 for b in data))
        check("%s LF only" % p.relative_to(ROOT), b"\r" not in data)


def test_python_compile():
    for p in (GUARD, DEADMAN, Path(__file__).resolve()):
        try:
            compile(p.read_text(), str(p), "exec")
            check("%s compiles" % p.name, True)
        except SyntaxError as err:
            check("%s compiles" % p.name, False, str(err))


def test_guard_units(tmp):
    conf = tmp / "guard.conf"
    conf.write_text(
        "# test config\n"
        "POWER_CAP_W=180   # inline comment\n"
        'FAN_PATH="none"\n'
        "ECC_ENFORCE=no\n"
        "GPU_NAME_MATCH='Tesla V100'\n"
        "GPU_COUNT=0\n"
        "FAN_CHANNELS=3\n"
        "FAN_PWM_CHANNELS=2,4,2,99\n"
        "STOP_UNITS=\n"
        "NVIDIA_SMI=/nonexistent/nvidia-smi\n")
    state = tmp / "state"
    g = load_module("ut_guard", GUARD, {
        "BEE_UNDERVOLT_CONF": str(conf),
        "V100_GUARD_STATE_DIR": str(state),
        "V100_GUARD_LOG": str(tmp / "guard.log"),
        "V100_GUARD_EMERG_DIR": str(tmp / "emerg"),
    })
    check("guard config inline comment int", g.POWER_MAX == 180, repr(g.POWER_MAX))
    check("guard config quoted skip fan", g.FAN == Path("/nonexistent-fan"), str(g.FAN))
    check("guard config bool no", g.ECC_ENFORCE is False)
    check("guard config quoted name", g.GPU_NAME_MATCH == "Tesla V100", repr(g.GPU_NAME_MATCH))
    check("guard config empty STOP_UNITS", g.STOP_UNITS == ())
    check("guard config SMI", g.SMI == "/nonexistent/nvidia-smi", g.SMI)
    check("guard _conf_value unquoted comment", g._conf_value(" 217   # 85% ") == "217")
    check("guard _conf_value quote hash", g._conf_value('"/path/#x"') == "/path/#x")
    check("guard FAN_PWM_CHANNELS parsed/deduped/bounded", g._fan_channel_list() == [2, 4], repr(g._fan_channel_list()))
    check("guard skip fan status", "skipped" in g._fan_status() and "FAN_PATH=none" in g._fan_status(), g._fan_status())
    check("guard fan_report skipped text", "skipped" in g.fan_report(), g.fan_report())
    check("guard explicit manual fan path honored", g._find_fan_path({"FAN_PATH": str(tmp)}) == tmp)
    check("guard FAN_PATH=skip honored", g._find_fan_path({"FAN_PATH": "skip"}) == Path("/nonexistent-fan"))
    check("guard FAN_PATH=none honored", g._find_fan_path({"FAN_PATH": "none"}) == Path("/nonexistent-fan"))
    fak_fan = tmp / "fakefan"
    fak_fan.mkdir()
    (fak_fan / "pwm1").write_text("50\n")
    (fak_fan / "pwm2_enable").write_text("0\n")
    (fak_fan / "pwm2").write_text("50\n")
    (fak_fan / "fan2_input").write_text("1000\n")
    (fak_fan / "pwm4_enable").write_text("0\n")
    (fak_fan / "pwm4").write_text("50\n")
    old_fan = g.FAN
    g.FAN = fak_fan
    g.fan_set(217, "test")
    check("guard fan_set writes selected FAN_PWM_CHANNELS only",
          (fak_fan / "pwm2").read_text().strip() == "217"
          and (fak_fan / "pwm4").read_text().strip() == "217"
          and (fak_fan / "pwm1").read_text().strip() == "50",
          (fak_fan / "pwm1").read_text())
    check("guard fan_set sets manual mode", (fak_fan / "pwm2_enable").read_text().strip() == "1"
          and (fak_fan / "pwm4_enable").read_text().strip() == "1")
    check("guard fan_report uses configured channels + no tach fallback",
          "fan2=1000" in g.fan_report() and "pwm4=217" in g.fan_report(), g.fan_report())
    g.fan_set(999, "clamp")
    check("guard fan_set clamps duty to 255", (fak_fan / "pwm2").read_text().strip() == "255")
    g.FAN = old_fan

    # Fan modes: quiet=217 default, max=255, custom=FAN_PWM; invalid falls back quiet.
    for idx, (mode, pwm, want_mode, want_duty) in enumerate([
            ("quiet", "50", "quiet", 217),
            ("quiet", "217", "quiet", 217),
            ("max", "50", "max", 255),
            ("custom", "128", "custom", 128),
            ("custom", "0", "custom", 0),
            ("custom", "255", "custom", 255),
            ("custom", "999", "custom", 255),
            ("custom", "-5", "custom", 217),
            ("custom", "abc", "custom", 217),
            ("turbo", "50", "quiet", 217),
    ]):
        fconf = tmp / ("fanmode%d.conf" % idx)
        fconf.write_text("FAN_PATH=none\nFAN_MODE=%s\nFAN_PWM=%s\n" % (mode, pwm))
        gm = load_module("ut_guard_fanmode%d" % idx, GUARD, {
            "BEE_UNDERVOLT_CONF": str(fconf),
            "V100_GUARD_STATE_DIR": str(tmp / ("fmstate%d" % idx)),
            "V100_GUARD_LOG": str(tmp / "guard.log"),
        })
        check("guard fan mode %r pwm %r -> mode %s duty %d" % (mode, pwm, want_mode, want_duty),
              gm.FAN_MODE == want_mode and gm.FAN_DUTY == want_duty,
              "mode=%r duty=%r fallback=%r" % (gm.FAN_MODE, gm.FAN_DUTY, gm.FAN_MODE_FALLBACK))
    check("guard _resolve_fan_duty max=255 quiet=217 custom clamps",
          g._resolve_fan_duty("max", 1) == 255 and g._resolve_fan_duty("quiet", 255) == 217
          and g._resolve_fan_duty("custom", 200) == 200
          and g._resolve_fan_duty("custom", 300) == 255,
          (g._resolve_fan_duty("max", 1), g._resolve_fan_duty("quiet", 255)))

    # Guard critical/emergency paths force 255 even in quiet/custom mode.
    mode_fan = tmp / "modefan"
    mode_fan.mkdir()
    (mode_fan / "pwm1").write_text("50\n")
    (mode_fan / "pwm1_enable").write_text("0\n")
    mconf = tmp / "quietfan.conf"
    mconf.write_text("FAN_PATH=%s\nFAN_MODE=quiet\nFAN_PWM=50\nFAN_CHANNELS=1\nFAN_PWM_CHANNELS=1\n"
                     % mode_fan.as_posix())
    gm = load_module("ut_guard_quietfan", GUARD, {
        "BEE_UNDERVOLT_CONF": str(mconf),
        "V100_GUARD_STATE_DIR": str(tmp / "qstate"),
        "V100_GUARD_LOG": str(tmp / "guard.log"),
        "V100_GUARD_EMERG_DIR": str(tmp / "qemerg"),
    })
    gm.fan_normal()
    check("guard quiet mode normal fan 217", (mode_fan / "pwm1").read_text().strip() == "217")
    gm.fan_full()
    check("guard fan_full forces 255 in quiet mode", (mode_fan / "pwm1").read_text().strip() == "255")
    gm.fan_normal()
    check("guard fan_normal restores quiet 217", (mode_fan / "pwm1").read_text().strip() == "217")
    check("guard critical temp forces full fan decision",
          gm.fan_should_force_full({"g": {"temp": 74, "mem_temp": 60}}) is False
          and gm.fan_should_force_full({"g": {"temp": 75, "mem_temp": 60}}) is True
          and gm.fan_should_force_full({"g": {"temp": 60, "mem_temp": 75}}) is True,
          "thresholds")
    # Custom 0 normal vs emergency: emergency_shutdown must still write 255.
    zero_fan = tmp / "zerofan"
    zero_fan.mkdir()
    (zero_fan / "pwm1").write_text("50\n")
    (zero_fan / "pwm1_enable").write_text("0\n")
    zconf = tmp / "zerofan.conf"
    zconf.write_text("FAN_PATH=%s\nFAN_MODE=custom\nFAN_PWM=0\nFAN_CHANNELS=1\nFAN_PWM_CHANNELS=1\n"
                     % zero_fan.as_posix())
    gz = load_module("ut_guard_zerofan", GUARD, {
        "BEE_UNDERVOLT_CONF": str(zconf),
        "V100_GUARD_STATE_DIR": str(tmp / "zstate"),
        "V100_GUARD_LOG": str(tmp / "guard.log"),
        "V100_GUARD_EMERG_DIR": str(tmp / "zemerg"),
    })
    gz.fan_normal()
    check("guard custom PWM 0 writes 0 in normal mode", (zero_fan / "pwm1").read_text().strip() == "0")
    gz.GPUS["u-test"] = "GPU0 test"
    gz.stop_gpu_workloads = lambda: None
    gz.capture_snapshot = lambda reason: tmp / "zsnap.log"
    gz.run = lambda args, timeout=2.0: SimpleNamespace(returncode=0, stdout="", stderr="")
    gz.emergency_shutdown("fan emergency override test")
    check("guard emergency forces 255 even with custom PWM 0",
          (zero_fan / "pwm1").read_text().strip() == "255", (zero_fan / "pwm1").read_text())

    bdf_cases = {
        "0000:02:00.0": "0000:02:00.0",
        "00000000:02:00.0": "0000:02:00.0",
        "02:00.0": "0000:02:00.0",
        "0000:2:0.0": "0000:02:00.0",
        "0000:0A:00.0": "0000:0a:00.0",
        "0000:0a:00.1": "0000:0a:00.1",
    }
    for raw, want in bdf_cases.items():
        got = g._norm_bdf(raw)
        check("guard norm_bdf %r" % raw, got == want, "got %r want %r" % (got, want))

    # model classification: V100S checked before V100; rejects unrelated GV100/T4/etc.
    model_cases = [
        ("Tesla V100-PCIE-16GB", "V100"),
        ("Tesla V100-SXM2-32GB", "V100"),
        ("NVIDIA Tesla V100-PCIE-32GB", "V100"),
        ("Tesla V100S-PCIE-32GB", "V100S"),
        ("NVIDIA Tesla V100S-PCIE-32GB", "V100S"),
        ("Tesla V100S", "V100S"),
        ("Tesla T4", None),
        ("Tesla P100-PCIE-16GB", None),
        ("Quadro GV100", None),
        ("GeForce RTX 4090", None),
        ("Tesla V1000", None),
        ("NVIDIA A100-SXM4-40GB", None),
        ("", None),
    ]
    for nm, want in model_cases:
        got = g._gpu_model(nm)
        check("guard _gpu_model(%r)=%r" % (nm, want), got == want, repr(got))

    fake_csv = (
        "0, Tesla V100-PCIE-16GB, GPU-aaa, 00000000:02:00.0\n"
        "1, Tesla V100-PCIE-16GB, GPU-bbb, 00000000:03:00.0\n"
        "2, GeForce RTX 4090, GPU-ccc, 00000000:04:00.0\n"
        "3, Tesla V100-SXM2-16GB, GPU-ddd, 0000:0A:00.0\n"
        "4, Tesla V100S-PCIE-32GB, GPU-eee, 00000000:05:00.0\n"
        "5, Tesla T4, GPU-fff, 00000000:06:00.0\n"
        "6, Quadro GV100, GPU-ggg, 00000000:07:00.0\n"
        "7, Tesla V1000, GPU-hhh, 00000000:08:00.0\n"
    )
    g.run = lambda args, timeout=3.0: SimpleNamespace(returncode=0, stdout=fake_csv, stderr="")
    g.GPU_NAME_MATCH = "V100"
    g._CFG["GPU_COUNT"] = "0"
    seen = g.detect_gpus()
    check("guard detect_gpus accepts V100+V100S, rejects other GPUs", len(g.GPUS) == 4, repr(list(g.GPUS)))
    check("guard detect_gpus labels include name+bdf",
          g.GPUS.get("GPU-aaa") == "GPU0 Tesla V100-PCIE-16GB (0000:02:00.0)",
          repr(g.GPUS.get("GPU-aaa")))
    check("guard detect_gpus normalizes uppercase BDF",
          any("(0000:0a:00.0)" in v for v in g.GPUS.values()), repr(g.GPUS))
    check("guard detect_gpus classifies V100S distinctly",
          g.GPU_MODELS.get("GPU-eee") == "V100S" and g.GPU_MODELS.get("GPU-aaa") == "V100"
          and g.GPU_MODELS.get("GPU-ddd") == "V100"
          and all(x not in g.GPUS for x in ("GPU-ccc", "GPU-fff", "GPU-ggg", "GPU-hhh")),
          repr(g.GPU_MODELS))
    # V100S-only GPU_NAME_MATCH accepts only V100S; unknown/custom filters fail closed.
    g.GPU_NAME_MATCH = "V100S"
    g.detect_gpus()
    check("guard GPU_NAME_MATCH=V100S selects only V100S", list(g.GPUS) == ["GPU-eee"], repr(g.GPUS))
    g.GPU_NAME_MATCH = "V100"
    g.detect_gpus()
    g._CFG["GPU_COUNT"] = "5"
    try:
        g.detect_gpus()
        check("guard detect_gpus enforces GPU_COUNT", False, "no exception")
    except RuntimeError:
        check("guard detect_gpus enforces GPU_COUNT", True)
    g._CFG["GPU_COUNT"] = "0"
    g.run = lambda args, timeout=3.0: SimpleNamespace(returncode=1, stdout="", stderr="driver down")
    try:
        g.detect_gpus()
        check("guard detect_gpus reports nvidia-smi failure", False, "no exception")
    except RuntimeError as err:
        check("guard detect_gpus reports nvidia-smi failure", "driver down" in str(err), str(err))
    g._CFG["GPU_COUNT"] = "0"
    g.run = lambda args, timeout=3.0: SimpleNamespace(
        returncode=0, stdout="0, Tesla T4, GPU-t4, 00000000:09:00.0\n", stderr="")
    try:
        g.detect_gpus()
        check("guard detect_gpus rejects unsupported model with clear message", False, "no exception")
    except RuntimeError as err:
        check("guard detect_gpus rejects unsupported model with clear message",
              "Tesla V100 / Tesla V100S (sm_70)" in str(err), str(err))

    # thermal decision table sanity
    check("guard decide ok", g.decide(40, 200)[0] == 200)
    check("guard decide warm", g.decide(66, 200)[0] == g.POWER_WARM)
    check("guard decide hot", g.decide(71, g.POWER_WARM)[0] == g.POWER_HOT)
    check("guard decide critical", g.decide(76, g.POWER_HOT)[0] == g.POWER_CRIT)
    # ECC snapshot tolerates N/A (ECC disabled)
    fields = ["ecc.errors.corrected.volatile.total", "ecc.errors.uncorrected.volatile.total",
              "ecc.errors.corrected.aggregate.total", "ecc.errors.uncorrected.aggregate.total",
              "ecc.errors.corrected.aggregate.device_memory", "ecc.errors.uncorrected.aggregate.device_memory",
              "ecc.errors.corrected.aggregate.register_file", "ecc.errors.uncorrected.aggregate.register_file",
              "ecc.errors.corrected.aggregate.l1_cache", "ecc.errors.uncorrected.aggregate.l1_cache",
              "ecc.errors.corrected.aggregate.l2_cache", "ecc.errors.uncorrected.aggregate.l2_cache"]
    snap = g.ecc_snapshot({k: "N/A" for k in fields})
    check("guard ecc_snapshot tolerates N/A", snap["agg_corr"] == 0 and snap["vol_uncorr"] == 0)
    snap2 = g.ecc_snapshot(dict({k: "0" for k in fields}, **{
        "ecc.errors.corrected.aggregate.total": "0",
        "ecc.errors.corrected.aggregate.device_memory": "3",
        "ecc.errors.corrected.aggregate.l1_cache": "2"}))
    check("guard ecc_snapshot max(total, sum) used", snap2["agg_corr"] == 5, repr(snap2))

    # emergency shutdown: populates GPUS/caps? Test latch + cap + snapshot calls.
    calls = []
    g.STATE_DIR = state
    g.EMERG_LOCK = state / "emergency.lock"
    g.GPUS.clear()
    g.GPUS["GPU-aaa"] = "GPU0 test"
    g.stop_gpu_workloads = lambda: calls.append("stop")
    g.capture_snapshot = lambda reason: calls.append("snap") or (tmp / "snap.log")
    g.fan_full = lambda: calls.append("fan")
    g.run = lambda args, timeout=2.0: calls.append("run:" + " ".join(args)) or SimpleNamespace(
        returncode=0, stdout="", stderr="")
    g.emergency_shutdown("unit test fault")
    check("guard emergency latches lock", g.EMERG_LOCK.exists())
    check("guard emergency stops workloads first", calls and calls[0] == "stop", repr(calls[:2]))
    check("guard emergency lowers power cap",
          any("run:" in c and "--power-limit=100" in c and "GPU-aaa" in c for c in calls), repr(calls))
    check("guard emergency writes snapshot", "snap" in calls)
    n = len(calls)
    g.emergency_shutdown("second fault")
    check("guard emergency lock idempotent", len(calls) == n)

    # --emergency with empty GPUS must detect GPUs before lowering caps.
    calls2 = []
    g.EMERG_LOCK.unlink()
    g.GPUS.clear()

    def fake_detect():
        g.GPUS["GPU-bbb"] = "GPU1 test"
        return {}
    g.detect_gpus = fake_detect
    g.stop_gpu_workloads = lambda: calls2.append("stop")
    g.capture_snapshot = lambda reason: calls2.append("snap") or (tmp / "snap2.log")
    g.fan_full = lambda: calls2.append("fan")
    g.run = lambda args, timeout=2.0: calls2.append("run:" + " ".join(args)) or SimpleNamespace(
        returncode=0, stdout="", stderr="")
    g.emergency_shutdown("external emergency")
    check("guard --emergency path detects GPUs for power caps",
          any("run:" in c and "--power-limit=100" in c and "GPU-bbb" in c for c in calls2),
          repr(calls2))

    # Per-model settings: mixed V100 (200 W, 1380 lock) + V100S (250 W, no lock).
    g.GPUS.clear()
    g.GPUS.update({"u-v100": "GPU0 Tesla V100-PCIE-16GB (0000:02:00.0)",
                   "u-v100s": "GPU1 Tesla V100S-PCIE-32GB (0000:03:00.0)"})
    g.GPU_MODELS.clear()
    g.GPU_MODELS.update({"u-v100": "V100", "u-v100s": "V100S"})
    g.GPU_INDICES.clear()
    g.GPU_INDICES.update({"u-v100": 0, "u-v100s": 1})
    for k in ("V100S_POWER_CAP_W", "V100S_SM_CLOCK_LOCK", "GPU1_POWER_CAP_W",
              "GPU1_SM_CLOCK_LOCK", "SM_CLOCK_LOCK", "V100_SM_CLOCK_LOCK"):
        g._CFG.pop(k, None)
    g._CFG["V100_POWER_CAP_W"] = "200"
    check("guard mixed model caps V100=200 V100S=250",
          g.gpu_power_cap("u-v100") == 200 and g.gpu_power_cap("u-v100s") == 250,
          (g.gpu_power_cap("u-v100"), g.gpu_power_cap("u-v100s")))
    check("guard mixed model clocks V100=1380 lock, V100S=no lock",
          g.gpu_clock_lock("u-v100") == "1380,1380" and g.gpu_clock_lock("u-v100s") is None,
          (g.gpu_clock_lock("u-v100"), g.gpu_clock_lock("u-v100s")))
    g._CFG["V100S_POWER_CAP_W"] = "240"
    g._CFG["V100S_SM_CLOCK_LOCK"] = "1597,1597"
    check("guard explicit V100S config override honored",
          g.gpu_power_cap("u-v100s") == 240 and g.gpu_clock_lock("u-v100s") == "1597,1597")
    g._CFG["GPU1_POWER_CAP_W"] = "230"
    check("guard GPU<n> override precedence over model key", g.gpu_power_cap("u-v100s") == 230)
    g._CFG["SM_CLOCK_LOCK"] = "off"
    check("guard SM_CLOCK_LOCK=off skips lock for V100",
          g.gpu_clock_lock("u-v100") is None, repr(g.gpu_clock_lock("u-v100")))
    for k in ("V100S_POWER_CAP_W", "V100S_SM_CLOCK_LOCK", "GPU1_POWER_CAP_W", "SM_CLOCK_LOCK"):
        g._CFG.pop(k, None)
    g._CFG["V100S_POWER_CAP_W"] = "250"
    g._CFG["V100S_SM_CLOCK_LOCK"] = "skip"

    # configure() applies per-card cap/clock policy on a mixed rig.
    conf_calls = []

    def fake_verify_gpu_set():
        g.GPUS.clear()
        g.GPUS.update({"u-v100": "GPU0 Tesla V100-PCIE-16GB (0000:02:00.0)",
                       "u-v100s": "GPU1 Tesla V100S-PCIE-32GB (0000:03:00.0)"})
        g.GPU_MODELS.clear()
        g.GPU_MODELS.update({"u-v100": "V100", "u-v100s": "V100S"})
        g.GPU_INDICES.clear()
        g.GPU_INDICES.update({"u-v100": 0, "u-v100s": 1})
        return {}

    g.verify_gpu_set = fake_verify_gpu_set
    g.configured_power = lambda uuid: 200 if uuid == "u-v100" else 250
    g.sample = lambda uuid: {
        "ecc.mode.current": "Enabled", "ecc.mode.pending": "Enabled",
        "retired_pages.single_bit_ecc.count": "0",
        "retired_pages.double_bit.count": "0", "retired_pages.pending": "No",
    }
    g.ecc_snapshot = lambda s: {
        "agg_corr": 0, "agg_uncorr": 0, "agg_corr_dm": 0, "agg_uncorr_dm": 0,
        "agg_corr_rf": 0, "agg_uncorr_rf": 0, "agg_corr_l1": 0, "agg_uncorr_l1": 0,
        "agg_corr_l2": 0, "agg_uncorr_l2": 0, "vol_corr": 0, "vol_uncorr": 0,
    }
    g.run = lambda args, timeout=3.0: conf_calls.append(list(args)) or SimpleNamespace(
        returncode=0, stdout="", stderr="")
    g._fsync_write = lambda path, text: Path(path).write_text(text)
    g.FAN = fak_fan
    (fak_fan / "pwm2").write_text("50\n")
    g.configure()
    check("guard configure applies normal fan duty (217 quiet), not emergency 255",
          (fak_fan / "pwm2").read_text().strip() == "217"
          and (fak_fan / "pwm4").read_text().strip() == "217",
          ((fak_fan / "pwm2").read_text(), (fak_fan / "pwm4").read_text()))
    g.FAN = old_fan
    check("guard configure V100 cap 200 + lgc 1380",
          [g.SMI, "-i", "u-v100", "--power-limit=200"] in conf_calls
          and [g.SMI, "-i", "u-v100", "-lgc", "1380,1380"] in conf_calls, repr(conf_calls))
    check("guard configure V100S cap 250 + rgc (no 1380 lock)",
          [g.SMI, "-i", "u-v100s", "--power-limit=250"] in conf_calls
          and [g.SMI, "-i", "u-v100s", "-rgc"] in conf_calls
          and [g.SMI, "-i", "u-v100s", "-lgc", "1380,1380"] not in conf_calls, repr(conf_calls))
    base_mix = json.loads(g.BASELINE.read_text())
    check("guard baseline records per-card model/cap/clock policy",
          base_mix["u-v100"].get("model") == "V100" and base_mix["u-v100"].get("power_cap_w") == 200
          and base_mix["u-v100"].get("sm_clock_lock") == "1380,1380"
          and base_mix["u-v100s"].get("model") == "V100S"
          and base_mix["u-v100s"].get("power_cap_w") == 250
          and base_mix["u-v100s"].get("sm_clock_lock") == "skip", repr(base_mix))

    # CLI dry-run: no GPU calls, no state dir created, correct messaging.
    dry_state = tmp / "dry-state"
    env = dict(os.environ, BEE_UNDERVOLT_CONF=str(conf), V100_GUARD_STATE_DIR=str(dry_state),
               V100_GUARD_LOG=str(tmp / "guard.log"), V100_GUARD_EMERG_DIR=str(tmp / "emerg"))
    r = subprocess.run([sys.executable, str(GUARD), "--dry-run"], capture_output=True, text=True, env=env)
    check("guard --dry-run rc 0", r.returncode == 0, r.stderr)
    check("guard --dry-run prints summary", "UnderVolta guard dry-run" in r.stdout and "host stays up" in r.stdout, r.stdout[:200])
    check("guard --dry-run prints V100/V100S model defaults",
          "Tesla V100 / Tesla V100S" in r.stdout and "V100S cap=" in r.stdout
          and "V100 cap=" in r.stdout, r.stdout[:800])
    check("guard --dry-run prints fan mode quiet 217 + emergency 255",
          "mode=quiet normal=217/255" in r.stdout and "emergency=255/255" in r.stdout,
          r.stdout[:1200])
    check("guard --dry-run no 'full poweroff' text", "full poweroff" not in r.stdout.lower())
    check("guard --dry-run writes no state", not dry_state.exists())
    r = subprocess.run([sys.executable, str(GUARD), "--help"], capture_output=True, text=True, env=env)
    check("guard --help rc 0", r.returncode == 0 and "--dry-run" in r.stdout
          and "--reset-baseline" in r.stdout)
    rb_state = tmp / "rb-state"
    rb_state.mkdir(parents=True, exist_ok=True)
    (rb_state / "emergency.lock").write_text("ECC fault test\n")
    rb_env = dict(os.environ, BEE_UNDERVOLT_CONF=str(conf), V100_GUARD_STATE_DIR=str(rb_state),
                  V100_GUARD_LOG=str(tmp / "guard.log"), V100_GUARD_EMERG_DIR=str(tmp / "emerg"))
    r = subprocess.run([sys.executable, str(GUARD), "--reset-baseline"],
                       capture_output=True, text=True, env=rb_env)
    check("guard --reset-baseline refuses while emergency lock latched",
          r.returncode == 2 and "emergency lock" in (r.stdout + r.stderr).lower()
          and "emergency-clear" in (r.stdout + r.stderr)
          and (rb_state / "emergency.lock").exists()
          and not (rb_state / "baseline.json").exists(), r.stdout + r.stderr)
    r = subprocess.run([sys.executable, str(GUARD), "--bogus-option"], capture_output=True, text=True, env=env)
    check("guard unknown option rejected", r.returncode == 2, r.stdout + r.stderr)
    if os.name == "posix":
        # Missing nvidia-smi/GPUs: configure writes standby baseline, exits 0.
        cstate = tmp / "cfg-state"
        em = tmp / "cfg-emerg"
        env2 = dict(os.environ, BEE_UNDERVOLT_CONF=str(conf), V100_GUARD_STATE_DIR=str(cstate),
                    V100_GUARD_LOG=str(tmp / "guard.log"), V100_GUARD_EMERG_DIR=str(em))
        r = subprocess.run([sys.executable, str(GUARD), "--configure"],
                           capture_output=True, text=True, env=env2)
        import json as _json
        base = _json.loads((cstate / "baseline.json").read_text()) if (cstate / "baseline.json").exists() else {}
        check("guard --configure missing GPU -> standby rc 0",
              r.returncode == 0 and base.get("standby") is True, r.stderr[-300:])
        r = subprocess.run([sys.executable, str(GUARD), "--emergency-test", "unit"],
                           capture_output=True, text=True, env=env2)
        check("guard --emergency-test writes snapshot (no latch)",
              r.returncode == 0 and (em / "v100-emergency-latest.log").exists()
              and not (cstate / "emergency.lock").exists(), r.stderr[-300:])
        r = subprocess.run([sys.executable, str(GUARD), "--reset-baseline"],
                           capture_output=True, text=True, env=env2)
        check("guard --reset-baseline without GPUs -> standby rc 1 (no crash)",
              r.returncode == 1 and "STANDBY" in (r.stdout + r.stderr), r.stdout + r.stderr)

    # config example parses cleanly in the guard parser (no hardcoded-breakage)
    g2 = load_module("ut_guard_ex", GUARD, {"BEE_UNDERVOLT_CONF": str(CONF_EX),
                                             "V100_GUARD_STATE_DIR": str(tmp / "s2")})
    check("conf example POWER_CAP_W", g2.POWER_MAX == 200, repr(g2.POWER_MAX))
    check("conf example FAN_PATH auto", g2._CFG.get("FAN_PATH") == "auto", repr(g2._CFG.get("FAN_PATH")))
    check("conf example GPU_COUNT int 0", g2._cfg_int("GPU_COUNT", -1) == 0)
    check("conf example FAN_PWM_CHANNELS 1,2,3", g2._fan_channel_list() == [1, 2, 3], repr(g2._fan_channel_list()))
    check("conf example fan mode default quiet 85% (217) + 255 emergency",
          g2.FAN_MODE == "quiet" and g2.FAN_DUTY == 217
          and g2._CFG.get("FAN_MODE") == "quiet" and g2._CFG.get("FAN_PWM") == "217"
          and "emergency=255/255" in g2._fan_mode_summary(),
          (g2.FAN_MODE, g2.FAN_DUTY, g2._fan_mode_summary()))
    check("conf example V100/V100S model policy keys",
          g2._CFG.get("V100_POWER_CAP_W") == "200"
          and g2._CFG.get("V100_SM_CLOCK_LOCK") == "1380,1380"
          and g2._CFG.get("V100S_POWER_CAP_W") == "250"
          and g2._CFG.get("V100S_SM_CLOCK_LOCK") == "skip", repr({k: g2._CFG.get(k) for k in (
              "V100_POWER_CAP_W", "V100_SM_CLOCK_LOCK", "V100S_POWER_CAP_W", "V100S_SM_CLOCK_LOCK")}))
    check("conf example STOP_UNITS empty default", len(g2.STOP_UNITS) == 0, repr(g2.STOP_UNITS))
    check("conf example NVIDIA_SMI", g2.SMI == "nvidia-smi", repr(g2.SMI))


def test_install_preflight_contract(tmp):
    """install.sh preflight imports scripts/bee-undervolt plan_payloads; check its contract."""
    try:
        loader = importlib.machinery.SourceFileLoader("ut_bu", str(SCRIPTS / "bee-undervolt"))
        spec = importlib.util.spec_from_loader("ut_bu", loader)
        bu = importlib.util.module_from_spec(spec)
        old_dwb = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        try:
            loader.exec_module(bu)
        finally:
            sys.dont_write_bytecode = old_dwb
    except Exception as err:
        check("install preflight can import bee-undervolt planner", False, str(err))
        return
    check("install preflight can import bee-undervolt planner", True)
    pdir = ROOT / "payloads"
    manifest = bu.parse_manifest((pdir / "manifest.tsv").read_text())
    check("manifest.tsv parses metadata/hashes rows", len(manifest) >= 3, repr(len(manifest)))
    check("no shipped .bin payloads in payloads/", not list(pdir.glob("*.bin")),
          repr([p.name for p in pdir.glob("*.bin")]))
    check("manifest metadata hash kept for 88.00.8D +200",
          manifest.get(("88.00.8D.00.08", 200, "0"), ("", "", 0))[1].startswith("ecde3955"))
    check("manifest has uniform +100 hashes/sizes",
          manifest.get(("88.00.8D.00.08", 100, "0")) ==
          ("gpu0_vfe_plus100.bin",
           "0e85df69ffbe1a830e09b823bd4c5e367335899e2988e30d95efe18019eab85a", 339968)
          and manifest.get(("88.00.4F.00.04", 100, "1")) ==
          ("gpu1_vfe_plus100.bin",
           "e6cbc1438cc42c06fc084406b79171635b55c0218bdc08d2be8bdc87638efdb9", 327680),
          repr(manifest.get(("88.00.8D.00.08", 100, "0"))))
    gpus = [
        {"index": "0", "name": "Tesla V100-PCIE-16GB", "vbios_version": "88.00.8D.00.08",
         "pci.bus_id": "00000000:02:00.0", "uuid": "GPU-aaa"},
        {"index": "1", "name": "Tesla V100-PCIE-16GB", "vbios_version": "88.00.4F.00.04",
         "pci.bus_id": "00000000:03:00.0", "uuid": "GPU-bbb"},
    ]
    # Without shipped .bin files a manifest match fails closed (no payload on disk).
    try:
        bu.plan_payloads(gpus, manifest, pdir, 200, 300)
        check("manifest match without .bin fails closed", False, "no exception")
    except bu.UndervoltError as err:
        check("manifest match without .bin fails closed",
              "manifest payload missing" in str(err) or "no payload" in str(err)
              or "not present" in str(err) or "does not ship" in str(err), str(err))
    # Explicit locally-generated payloads work per-card with mixed vBIOS.
    pay0 = tmp / "gpu0_vfe_plus200.bin"
    pay1 = tmp / "gpu1_vfe_plus300.bin"
    pay0.write_bytes(b"A" * 4096)
    pay1.write_bytes(b"B" * 8192)
    try:
        plan = bu.plan_payloads(gpus, manifest, pdir, 200, 300,
                                gpu0_payload=str(pay0), gpu1_payload=str(pay1))
        names = [Path(p["src"]).name for p in plan]
        check("preflight mixed vBIOS explicit payloads per GPU",
              names == ["gpu0_vfe_plus200.bin", "gpu1_vfe_plus300.bin"] and all(p["explicit"] for p in plan), repr(names))
        check("preflight normalizes BDFs", [p["bdf"] for p in plan] == ["0000:02:00.0", "0000:03:00.0"])
    except Exception as err:
        check("preflight mixed vBIOS explicit payloads per GPU", False, str(err))
    bad = [dict(gpus[0], vbios_version="99.99.99.99")]
    try:
        bu.plan_payloads(bad, manifest, pdir, 20, 35)
        check("preflight unknown vBIOS fails closed", False, "no exception")
    except bu.UndervoltError as err:
        check("preflight unknown vBIOS fails closed",
              "no payload for GPU0" in str(err) and "99.99.99.99" in str(err), str(err))
    custom = tmp / "custom_payload.bin"
    custom.write_bytes(b"X" * 4096)
    try:
        plan = bu.plan_payloads(bad, manifest, pdir, 20, 35, gpu0_payload=str(custom))
        check("preflight explicit payload allows unknown vBIOS",
              len(plan) == 1 and plan[0]["explicit"] and Path(plan[0]["src"]) == custom.resolve())
    except Exception as err:
        check("preflight explicit payload allows unknown vBIOS", False, str(err))
    try:
        bu.plan_payloads(gpus, manifest, pdir, 0, 300, gpu0_payload=str(pay0), gpu1_payload=str(pay1))
        check("preflight rejects non-positive offset", False, "no exception")
    except bu.UndervoltError as err:
        check("preflight rejects non-positive offset", "positive" in str(err), str(err))
    # Optional generator integration test when local vBIOS backups are available
    # (never required in repo; generator is owned by stress-cli agent).
    gen = ROOT / "tools" / "build_vfe_payload.py"
    dump_candidates = (ROOT.parent / "v100-offline", ROOT.parent.parent / "v100-offline")
    dump_dir = next((d for d in dump_candidates
                     if (d / "gpu0_vbios_backup.rom").is_file()
                     and (d / "gpu1_vbios_backup.rom").is_file()), None)
    if gen.is_file() and dump_dir is not None:
        d0 = dump_dir / "gpu0_vbios_backup.rom"
        d1 = dump_dir / "gpu1_vbios_backup.rom"
        import hashlib
        def gen_payload(dump, vbios, offset, out):
            return subprocess.run([sys.executable, str(gen), "--dump", str(dump),
                                   "--vbios", vbios, "--offset", str(offset),
                                   "--output", str(out)], capture_output=True, text=True)
        o0 = tmp / "gen0_200.bin"
        o1 = tmp / "gen1_300.bin"
        o100_0 = tmp / "gen0_100.bin"
        o100_1 = tmp / "gen1_100.bin"
        r0 = gen_payload(d0, "88.00.8D.00.08", 200, o0)
        r1 = gen_payload(d1, "88.00.4F.00.04", 300, o1)
        r100_0 = gen_payload(d0, "88.00.8D.00.08", 100, o100_0)
        r100_1 = gen_payload(d1, "88.00.4F.00.04", 100, o100_1)
        check("generator builds +200 payload matching manifest hash",
              r0.returncode == 0 and hashlib.sha256(o0.read_bytes()).hexdigest()
              == "ecde395525fd5ec3205f0f239304bdb4b238265ba6599db4c91f9443f5a11f95", r0.stderr)
        check("generator builds +300 payload matching manifest hash",
              r1.returncode == 0 and hashlib.sha256(o1.read_bytes()).hexdigest()
              == "259b65ec9ddee3f833b5ae9c950706a82930df12540e2d075657fcc0bef0e2b0", r1.stderr)
        check("generator builds uniform +100 GPU0 payload matching manifest",
              r100_0.returncode == 0 and o100_0.stat().st_size == 339968
              and hashlib.sha256(o100_0.read_bytes()).hexdigest()
              == "0e85df69ffbe1a830e09b823bd4c5e367335899e2988e30d95efe18019eab85a", r100_0.stderr)
        check("generator builds uniform +100 GPU1 payload matching manifest",
              r100_1.returncode == 0 and o100_1.stat().st_size == 327680
              and hashlib.sha256(o100_1.read_bytes()).hexdigest()
              == "e6cbc1438cc42c06fc084406b79171635b55c0218bdc08d2be8bdc87638efdb9", r100_1.stderr)
        check("generator builds explicit lower +20 payload from own dump",
              gen_payload(d0, "88.00.8D.00.08", 20, tmp / "gen0_20.bin").returncode == 0)
        bad_out = tmp / "gen_bad.bin"
        rb = gen_payload(d0, "88.00.4F.00.04", 200, bad_out)
        check("generator refuses wrong vBIOS mismatch",
              rb.returncode != 0 and not bad_out.exists(), rb.stderr[:200])
        rc = subprocess.run([sys.executable, str(gen), "--check-dump", str(d0)],
                            capture_output=True, text=True)
        check("generator --check-dump validates own dump without writing",
              rc.returncode == 0 and "PASS" in rc.stdout and "88.00.8D.00.08" in rc.stdout,
              rc.stdout + rc.stderr)
    else:
        print("SKIP: local v100 backup dumps/generator not present; generator integration skipped")


def test_deadman(tmp):
    state = tmp / "dm-state"
    state.mkdir()
    hb = state / "heartbeat.json"
    env = dict(os.environ, V100_GUARD_STATE_DIR=str(state), V100_DEADMAN_MAX_AGE="60",
               V100_SYSTEMCTL=sys.executable, V100_GUARD=str(tmp / "missing-guard"))
    # fresh heartbeat
    import json
    import time
    hb.write_text(json.dumps({"ts": time.time(), "armed": True}))
    r = subprocess.run([sys.executable, str(DEADMAN), "--dry-run"], capture_output=True, text=True, env=env)
    check("deadman fresh heartbeat skips", r.returncode == 0 and "SKIP: heartbeat fresh" in r.stdout, r.stdout + r.stderr)
    # standby unarmed
    hb.write_text(json.dumps({"ts": time.time() - 500, "armed": False, "reason": "no GPUs"}))
    r = subprocess.run([sys.executable, str(DEADMAN), "--dry-run"], capture_output=True, text=True, env=env)
    check("deadman unarmed skips", r.returncode == 0 and "standby/unarmed" in r.stdout, r.stdout + r.stderr)
    # stale + deliberately stopped service (fake systemctl = python -> nonzero)
    hb.write_text(json.dumps({"ts": time.time() - 500, "armed": True}))
    r = subprocess.run([sys.executable, str(DEADMAN), "--dry-run"], capture_output=True, text=True, env=env)
    check("deadman stale + stopped service skips",
          r.returncode == 0 and "deliberately stopped" in r.stdout, r.stdout + r.stderr)
    # lock present
    (state / "emergency.lock").write_text("fault\n")
    r = subprocess.run([sys.executable, str(DEADMAN), "--dry-run"], capture_output=True, text=True, env=env)
    check("deadman lock present skips", r.returncode == 0 and "emergency lock" in r.stdout, r.stdout + r.stderr)
    (state / "emergency.lock").unlink()
    # missing heartbeat
    hb.unlink()
    r = subprocess.run([sys.executable, str(DEADMAN), "--dry-run"], capture_output=True, text=True, env=env)
    check("deadman missing heartbeat skips", r.returncode == 0 and "no heartbeat" in r.stdout, r.stdout + r.stderr)

    dm = load_module("ut_deadman", DEADMAN, {"V100_GUARD_STATE_DIR": str(state)})
    cases = [
        (SimpleNamespace(returncode=0, stdout="active\n"), True, "active"),
        (SimpleNamespace(returncode=0, stdout="activating\n"), True, "activating"),
        (SimpleNamespace(returncode=0, stdout="failed\n"), True, "failed"),
        (SimpleNamespace(returncode=0, stdout="inactive\n"), False, "inactive"),
        (SimpleNamespace(returncode=0, stdout="deactivating\n"), False, "deactivating"),
    ]
    for resp, want, label in cases:
        with mock.patch.object(dm.subprocess, "run", return_value=resp):
            got = dm.guard_service_active()
        check("deadman guard_service_active(%s)=%s" % (label, want), got is want, repr(got))
    # fallback to is-active when show fails
    with mock.patch.object(dm.subprocess, "run", side_effect=[
            SimpleNamespace(returncode=1, stdout="", stderr=""),
            SimpleNamespace(returncode=0, stdout="", stderr="")]):
        check("deadman is-active fallback active", dm.guard_service_active() is True)
    with mock.patch.object(dm.subprocess, "run", side_effect=OSError("no systemctl")):
        check("deadman systemctl unavailable trusts heartbeat", dm.guard_service_active() is True)

    # stale + active -> WOULD_EMERGENCY in dry-run (mock service state)
    hb.write_text(json.dumps({"ts": time.time() - 500, "armed": True}))
    dm.DRY = True
    with mock.patch.object(dm, "guard_service_active", return_value=True):
        rc = dm.main()
    check("deadman stale + active triggers (dry-run rc 0)", rc == 0)
    # non-dry run with missing guard reports error (does not silently pass)
    dm.DRY = False
    with mock.patch.object(dm, "guard_service_active", return_value=True):
        with mock.patch.object(dm, "GUARD", str(tmp / "no-such-guard")):
            rc = dm.main()
    check("deadman missing guard binary returns error", rc == 1, repr(rc))


def test_units_and_install_text():
    text = {p.name: p.read_text() for p in UNITS}
    vfe = text["v100-vfe-undervolt.service"]
    for token in ("Before=v100-dual-protection.service", "v100-dual-health.service",
                  "nvidia-persistenced.service", "v100-deadman.timer"):
        check("vfe unit has %s" % token, token in vfe)
    check("vfe unit waits for modules-load", "systemd-modules-load.service" in vfe)
    prot = text["v100-dual-protection.service"]
    check("protection After vfe", "After=systemd-modules-load.service v100-vfe-undervolt.service" in prot)
    check("protection tolerant modprobe f71882fg", "-/usr/sbin/modprobe f71882fg" in prot and "-/sbin/modprobe f71882fg" in prot)
    check("protection ExecStartPost fan-max", "ExecStartPost=-/usr/local/libexec/v100-fan-max.sh" in prot)
    health = text["v100-dual-health.service"]
    check("health Requires protection", "Requires=v100-dual-protection.service" in health)
    check("health After protection/vfe", "After=v100-dual-protection.service v100-vfe-undervolt.service" in health)
    check("health Type=notify", "Type=notify" in health and "WatchdogSec=" in health)
    check("health Restart=always", "Restart=always" in health)
    dm_svc = text["v100-deadman.service"]
    check("deadman service runs v100-deadman.py", "ExecStart=/usr/local/libexec/v100-deadman.py" in dm_svc)
    check("deadman service TimeoutStartSec covers trigger", "TimeoutStartSec=45" in dm_svc)
    timer = text["v100-deadman.timer"]
    check("deadman timer every 5s", "OnUnitActiveSec=5s" in timer and "Unit=v100-deadman.service" in timer)
    inst = INSTALL.read_text()
    for token in ("--gpu0-offset", "--gpu1-offset", "--stress-seconds", "--no-apply",
                  "--uninstall", "--gpu0-payload", "--gpu1-payload", "--force",
                  "--gpu0-dump", "--gpu1-dump", "--gpu2-dump", "--gpu3-dump",
                  "--gpu2-payload", "--gpu3-payload", "--persist", "--fan-discover",
                  "--offset", "--calibrate", "--soak-seconds", "--max-offset",
                  "--fan-mode", "--fan-pwm",
                  "v100-fan-max.sh"):
        check("install.sh handles %s" % token, token in inst)
    check("install.sh writes --fan-mode/--fan-pwm to undervolt.conf",
          "FAN_CONF_UPDATES+=(\"FAN_MODE=$FAN_MODE_FLAG\")" in inst
          and "FAN_CONF_UPDATES+=(\"FAN_PWM=$FAN_PWM_FLAG\")" in inst
          and "FAN_MODE_FLAG=\"custom\"" in inst
          and "--fan-mode must be quiet, max, or custom" in inst
          and "--fan-pwm must be an integer 0..255" in inst)
    check("install.sh uniform default floor +100 for every GPU",
          "GPU0_OFFSET=100\n" in inst and "GPU1_OFFSET=100\n" in inst
          and "GPU0_OFFSET=20\n" not in inst and "GPU1_OFFSET=35\n" not in inst
          and "GPU0_OFFSET=200" not in inst and "GPU1_OFFSET=300" not in inst)
    check("install.sh warns vBIOS match does not mean safe offset",
          "matching vBIOS does NOT mean an offset is safe" in inst.lower()
          or "matching vBIOS does not mean an offset is safe" in inst.lower()
          or "matching vBIOS does NOT guarantee" in inst)
    check("install.sh calibrate flow implemented",
          "/usr/local/sbin/bee-undervolt calibrate" in inst
          and 'CAL_ARGS+=(--soak-seconds "$SOAK_SECONDS")' in inst
          and 'CAL_ARGS+=(--max-offset "$MAX_OFFSET")' in inst
          and "smart calibration" in inst
          and inst.index("smart calibration failed") < inst.index("# 6) Verify after apply")
          and "--calibrate chooses offsets automatically" in inst
          and "--calibrate requires" in inst)
    check("install.sh dump helper hints use --check-dump",
          "--check-dump" in inst and "nvcc" in inst
          and "nvflash --save" in inst and "/sys/bus/pci/devices/<BDF>/rom" in inst)
    check("install.sh try-before-boot default",
          "TRY ONLY (current boot; reboot restores stock)" in inst
          and "systemctl disable \"${BOOT_UNITS[@]}\"" in inst
          and "TRY SUCCESSFUL - CURRENT BOOT ONLY (boot persistence DISABLED)" in inst)
    check("install.sh persist enable only after verify/stress",
          inst.index("# 6) Verify after apply") < inst.index("# 7) Only after success")
          and inst.index("# 7) Only after success") < inst.index("/usr/local/sbin/bee-undervolt persist")
          and "systemctl enable \"${BOOT_UNITS[@]}\"" not in inst)
    check("install.sh rejects --no-apply --persist",
          '[ "$APPLY_NOW" != 1 ] && [ "$PERSIST" = 1 ]' in inst)
    check("install.sh preflights vBIOS before installing anything",
          "preflight: checking each GPU vBIOS" in inst
          and inst.index("preflight: checking each GPU vBIOS") < inst.index("install -d /etc/v100"))
    check("install.sh preflight uses per-GPU manifest matching",
          "plan_payloads(gpus, manifest" in inst and "parse_manifest" in inst)
    check("install.sh preflight invokes generator for dumps",
          "build_vfe_payload.py" in inst and '"--dump"' in inst
          and '"--vbios"' in inst and '"--output"' in inst)
    check("install.sh preflight verifies generated payload against manifest hash",
          "generated payload SHA256 mismatch" in inst and "sha256_file" in inst)
    check("install.sh no longer copies shipped payload binaries",
          'cp -f "$REPO_DIR"/payloads/*' not in inst
          and "install -m 0644 \"$REPO_DIR/payloads/manifest.tsv\"" in inst)
    check("install.sh fail-closed message when no payload",
          "UnderVolta does not" in inst and "Never reuse another card's" in inst)
    try:
        pre = inst.split("<<'PY'\n", 1)[1].split("\nPY\nthen", 1)[0]
        compile(pre, "install.sh:preflight", "exec")
        check("install.sh preflight Python compiles", "sys.dont_write_bytecode = True" in pre)
    except Exception as err:
        check("install.sh preflight Python compiles", False, str(err))
    usage_txt = inst.split("usage() {", 1)[1].split("cat <<'EOF'\n", 1)[1].split("\nEOF", 1)[0]
    check("install.sh usage has no leaked shell line", "set -euo" not in usage_txt and "Options:" in usage_txt)
    check("install.sh usage documents no shipped binaries + uniform +100 floor",
          "No modified NVIDIA firmware binaries are shipped" in usage_txt
          and "UNIFORM +100" in usage_txt and "+100" in usage_txt
          and "+20 GPU0" not in usage_txt and "+35 GPU1" not in usage_txt
          and "TRY" in usage_txt and "--persist" in usage_txt)
    check("install.sh usage documents calibrate + dump check helper",
          all(t in usage_txt for t in ("--calibrate", "--soak-seconds", "--max-offset",
                                       "--offset", "--check-dump", "NVFlash", "sysfs")))
    check("install.sh usage documents fan modes quiet/max/custom + emergency 255",
          all(t in usage_txt for t in ("--fan-mode", "quiet", "max", "custom",
                                       "--fan-pwm", "217", "255", "ALWAYS force 255")))
    check("install.sh usage documents Tesla V100 + V100S support/untested defaults",
          all(t in usage_txt for t in ("Tesla V100", "V100S", "UNTESTED", "250 W",
                                       "1597", "1107", "skip", "Mixed V100 + V100S")))
    check("install.sh preflight rejects non-V100/V100S via explicit gpu_model",
          "def gpu_model(name):" in inst
          and "not a supported GPU; supported: NVIDIA Tesla V100 / Tesla V100S (sm_70)" in inst
          and '"V100" not in' not in inst)
    # Recovery-path source checks (owned files): RAM-only injector + uninstall.
    inj_txt = INJECTOR.read_text()
    check("injector writes only RAM registry key (no flash tools)",
          "/proc/driver/nvidia/gpus/$bdf/registry" in inj_txt
          and "nvflash" not in inj_txt.lower()
          and "/dev/mtd" not in inj_txt
          and "vbios=" in inj_txt)
    check("injector modprobe block matches uninstall cleanup path",
          "MODPROBE_CONF=/etc/modprobe.d/zz-v100-vfe-undervolt.conf" in inj_txt
          and "zz-v100-vfe-undervolt.conf" in inst)
    check("install.sh --uninstall disables all guard units + removes modprobe block",
          all(u in inst for u in ("v100-deadman.timer", "v100-deadman.service",
                                  "v100-dual-health.service", "v100-dual-protection.service",
                                  "v100-vfe-undervolt.service"))
          and "rm -f /etc/modprobe.d/zz-v100-vfe-undervolt.conf" in inst
          and "systemctl daemon-reload" in inst)
    guard_txt = GUARD.read_text()
    check("guard emergency snapshot paths documented in code",
          'EMERG_DIR = Path(os.environ.get("V100_GUARD_EMERG_DIR", "/var/log"))' in guard_txt
          and 'EMERG_LATEST = EMERG_DIR / "v100-emergency-latest.log"' in guard_txt
          and "no automatic poweroff" in guard_txt.lower())
    check("install.sh has V100S NOTE/untested warning",
          "Tesla V100S detected" in inst and "UNTESTED" in inst
          and "PF_HAS_V100S" in inst)
    try:
        import re as _re2
        m = _re2.search(r"def gpu_model\(name\):\n(?:    .*\n)+", pre)
        ns = {"re": _re2}
        exec(m.group(0), ns)
        gm = ns["gpu_model"]
        want_models = [("Tesla V100-PCIE-16GB", "V100"), ("Tesla V100-SXM2-32GB", "V100"),
                       ("Tesla V100S-PCIE-32GB", "V100S"), ("NVIDIA Tesla V100S-PCIE-32GB", "V100S"),
                       ("Tesla T4", None), ("Tesla P100-PCIE-16GB", None),
                       ("Quadro GV100", None), ("Tesla V1000", None), ("", None)]
        ok_all = all(gm(nm) == want for nm, want in want_models)
        check("install preflight gpu_model accepts V100/V100S, rejects others",
              ok_all, repr([(nm, gm(nm)) for nm, _ in want_models]))
    except Exception as err:
        check("install preflight gpu_model accepts V100/V100S, rejects others", False, str(err))
    check("manifest comments document V100S (own dump, no shipped rows)",
          "Tesla V100S" in MANIFEST.read_text() and "No V100S vBIOS rows" in MANIFEST.read_text())
    check("systemd units mention V100/V100S",
          "V100S" in text["v100-vfe-undervolt.service"]
          and "V100S" in text["v100-dual-protection.service"]
          and "V100S" in text["v100-dual-health.service"])
    # No hardcoded GPU UUIDs or specific BDF assumptions in runtime files.
    import re as _re
    uuid_re = _re.compile(r"\bGPU-[0-9a-fA-F]{8}-[0-9a-fA-F-]{8,}")
    for p in [GUARD, DEADMAN, INJECTOR, FANMAX, INSTALL] + UNITS:
        t = p.read_text()
        bad_uuid = bool(uuid_re.search(t))
        bad_bdf = any(x in t for x in ("0000:02:00.0", "0000:03:00.0"))
        check("%s has no hardcoded UUID/BDF assumption" % p.name, not bad_uuid and not bad_bdf,
              "uuid=%s bdf=%s" % (bad_uuid, bad_bdf))


def test_shell(bash, tmp):
    if not bash:
        print("SKIP: bash not found; shell syntax/dry-run tests skipped")
        return
    for sh in (INJECTOR, FANMAX, INSTALL):
        r = subprocess.run([bash, "-n", str(sh)], capture_output=True, text=True)
        check("%s bash -n" % sh.name, r.returncode == 0, r.stderr)

    p0 = tmp / "p0.bin"
    p1 = tmp / "p1.bin"
    p0.write_bytes(b"PAYLOAD0" * 8)
    p1.write_bytes(b"PAYLOAD1" * 16)
    conf = tmp / "undervolt.conf"
    conf.write_text(
        "GPU0_BDF=02:00.0\n"
        "GPU0_PAYLOAD=%s\n"
        "GPU1_BDF=0000:03:00.0\n"
        "GPU1_PAYLOAD=%s\n"
        "FAN_PATH=none\n" % (p0.as_posix(), p1.as_posix()))
    env = dict(os.environ, BEE_UNDERVOLT_CONF=str(conf))
    r = subprocess.run([bash, str(INJECTOR), "--dry-run"], capture_output=True, text=True, env=env)
    check("injector --dry-run rc 0", r.returncode == 0, r.stdout + r.stderr)
    check("injector --dry-run normalizes BDF", "BDF=0000:02:00.0" in r.stdout, r.stdout)
    check("injector --dry-run plans 2 GPUs", "DRY-RUN OK: 2 GPU slot(s) validated" in r.stdout, r.stdout)
    check("injector --dry-run writes no modprobe conf", not Path("/etc/modprobe.d/zz-v100-vfe-undervolt.conf").exists()
          or os.geteuid() != 0)
    # error paths
    r = subprocess.run([bash, str(INJECTOR), "--dry-run"], capture_output=True, text=True,
                       env=dict(os.environ, BEE_UNDERVOLT_CONF=str(tmp / "missing.conf")))
    check("injector missing config fails", r.returncode == 1 and "missing" in (r.stdout + r.stderr).lower())
    bad = tmp / "bad.conf"
    bad.write_text("GPU0_BDF=not-a-bdf\nGPU0_PAYLOAD=%s\n" % p0.as_posix())
    r = subprocess.run([bash, str(INJECTOR), "--dry-run"], capture_output=True, text=True,
                       env=dict(os.environ, BEE_UNDERVOLT_CONF=str(bad)))
    check("injector invalid BDF fails", r.returncode == 1 and "invalid" in (r.stdout + r.stderr).lower())
    bad.write_text("GPU0_BDF=0000:02:00.0\nGPU0_PAYLOAD=%s\nGPU1_BDF=02:00.0\nGPU1_PAYLOAD=%s\n"
                   % (p0.as_posix(), p1.as_posix()))
    r = subprocess.run([bash, str(INJECTOR), "--dry-run"], capture_output=True, text=True,
                       env=dict(os.environ, BEE_UNDERVOLT_CONF=str(bad)))
    check("injector duplicate BDF fails", r.returncode == 1 and "duplicate" in (r.stdout + r.stderr).lower())
    bad.write_text("GPU0_BDF=0000:02:00.0\nGPU0_PAYLOAD=%s\n" % (tmp / "nope.bin").as_posix())
    r = subprocess.run([bash, str(INJECTOR), "--dry-run"], capture_output=True, text=True,
                       env=dict(os.environ, BEE_UNDERVOLT_CONF=str(bad)))
    check("injector missing payload fails", r.returncode == 1 and "payload" in (r.stdout + r.stderr).lower())
    r = subprocess.run([bash, str(INJECTOR), "--bogus"], capture_output=True, text=True, env=env)
    check("injector unknown arg fails", r.returncode == 2)
    # fan-max: skip path is a clean no-op
    r = subprocess.run([bash, str(FANMAX)], capture_output=True, text=True, env=env)
    check("fan-max skip/no-controller rc 0", r.returncode == 0, r.stderr)
    # install.sh: help and arg validation are non-root safe
    r = subprocess.run([bash, str(INSTALL), "--help"], capture_output=True, text=True)
    check("install.sh --help rc 0", r.returncode == 0 and "--uninstall" in r.stdout and "set -euo" not in r.stdout,
          r.stdout + r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--gpu0-offset"], capture_output=True, text=True)
    check("install.sh missing option value fails cleanly",
          r.returncode == 1 and "requires a value" in r.stderr, r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--gpu0-offset", "abc"], capture_output=True, text=True)
    check("install.sh non-integer offset fails cleanly",
          r.returncode == 1 and "integer" in r.stderr, r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--gpu0-offset", "-5"], capture_output=True, text=True)
    check("install.sh negative offset fails cleanly",
          r.returncode == 1 and "positive integer" in r.stderr, r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--stress-seconds", "-1"], capture_output=True, text=True)
    check("install.sh negative stress fails cleanly",
          r.returncode == 1 and "non-negative" in r.stderr, r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--bogus"], capture_output=True, text=True)
    check("install.sh unknown option fails", r.returncode == 1 and "unknown option" in r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--persist", "--no-apply"], capture_output=True, text=True)
    check("install.sh rejects --no-apply --persist before side effects",
          r.returncode == 1 and "cannot combine" in r.stderr, r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--gpu0-payload", "a.bin", "--gpu0-dump", "b.rom"],
                       capture_output=True, text=True)
    check("install.sh rejects payload+dump for same GPU",
          r.returncode == 1 and "not both" in r.stderr, r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--gpu1-dump"], capture_output=True, text=True)
    check("install.sh missing dump value fails cleanly",
          r.returncode == 1 and "requires a value" in r.stderr, r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--soak-seconds", "30"], capture_output=True, text=True)
    check("install.sh --soak-seconds requires --calibrate",
          r.returncode == 1 and "requires --calibrate" in r.stderr, r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--max-offset", "300"], capture_output=True, text=True)
    check("install.sh --max-offset requires --calibrate",
          r.returncode == 1 and "requires --calibrate" in r.stderr, r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--calibrate", "--no-apply"], capture_output=True, text=True)
    check("install.sh rejects --calibrate --no-apply",
          r.returncode == 1 and "cannot combine with --no-apply" in r.stderr, r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--calibrate", "--offset", "150"], capture_output=True, text=True)
    check("install.sh rejects --calibrate with explicit offset",
          r.returncode == 1 and "do not combine" in r.stderr, r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--calibrate", "--gpu0-offset", "100"], capture_output=True, text=True)
    check("install.sh rejects --calibrate with --gpu0-offset",
          r.returncode == 1 and "do not combine" in r.stderr, r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--calibrate", "--max-offset", "50"], capture_output=True, text=True)
    check("install.sh rejects --max-offset below +100 floor",
          r.returncode == 1 and "must be >= 100" in r.stderr, r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--calibrate", "--max-offset", "501"], capture_output=True, text=True)
    check("install.sh rejects --max-offset above hard max 500",
          r.returncode == 1 and "<= 500" in r.stderr, r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--calibrate", "--max-offset", "abc"], capture_output=True, text=True)
    check("install.sh rejects non-integer --max-offset",
          r.returncode == 1 and "positive integer" in r.stderr, r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--calibrate", "--soak-seconds", "-5"], capture_output=True, text=True)
    check("install.sh rejects negative --soak-seconds",
          r.returncode == 1 and "non-negative" in r.stderr, r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--calibrate", "--gpu0-payload", "x.bin"], capture_output=True, text=True)
    check("install.sh rejects --calibrate with explicit payload",
          r.returncode == 1 and "not --gpu0-payload" in r.stderr, r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--offset", "0"], capture_output=True, text=True)
    check("install.sh rejects non-positive --offset",
          r.returncode == 1 and "positive integer" in r.stderr, r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--offset", "abc"], capture_output=True, text=True)
    check("install.sh rejects non-integer --offset",
          r.returncode == 1 and "positive integer" in r.stderr, r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--fan-mode", "turbo"], capture_output=True, text=True)
    check("install.sh rejects invalid --fan-mode",
          r.returncode == 1 and "--fan-mode must be quiet, max, or custom" in r.stderr, r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--fan-mode"], capture_output=True, text=True)
    check("install.sh --fan-mode missing value fails cleanly",
          r.returncode == 1 and "requires a value" in r.stderr, r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--fan-pwm", "256"], capture_output=True, text=True)
    check("install.sh rejects --fan-pwm above 255",
          r.returncode == 1 and "integer 0..255" in r.stderr, r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--fan-pwm", "-1"], capture_output=True, text=True)
    check("install.sh rejects negative --fan-pwm",
          r.returncode == 1 and "integer 0..255" in r.stderr, r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--fan-pwm", "abc"], capture_output=True, text=True)
    check("install.sh rejects non-integer --fan-pwm",
          r.returncode == 1 and "integer 0..255" in r.stderr, r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--fan-pwm", "999999999999"], capture_output=True, text=True)
    check("install.sh rejects huge --fan-pwm",
          r.returncode == 1 and "integer 0..255" in r.stderr, r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--fan-mode", "custom", "--fan-pwm", "0"],
                       capture_output=True, text=True)
    check("install.sh warns on custom --fan-pwm 0 (then root check)",
          "emergency/critical guard paths still force 255" in r.stderr, r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--fan-pwm", "128"], capture_output=True, text=True)
    check("install.sh --fan-pwm alone implies FAN_MODE=custom",
          "selecting FAN_MODE=custom" in (r.stdout + r.stderr), r.stdout + r.stderr)
    r = subprocess.run([bash, str(INSTALL), "--help"], capture_output=True, text=True)
    check("install.sh help documents try/persist/dumps/uniform +100/calibrate",
          all(t in r.stdout for t in ("--gpu0-dump", "--gpu1-dump", "--persist", "--fan-discover",
                                     "TRY-BEFORE-BOOT", "UNIFORM +100", "--calibrate",
                                     "--soak-seconds", "--max-offset", "--check-dump",
                                     "--fan-mode", "--fan-pwm", "quiet", "max", "custom")))
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        r = subprocess.run([bash, str(INSTALL), "--no-apply"], capture_output=True, text=True)
        check("install.sh requires root", r.returncode == 1 and "root" in r.stderr, r.stderr)

    # fan discovery with a fake sysfs tree (no GPU/root needed)
    fakeroot = tmp / "fakesys"
    chip = fakeroot / "devices" / "platform" / "f71882fg.656"
    chip.mkdir(parents=True)
    for n, val in ((1, "128"), (2, "128")):
        (chip / ("pwm%d" % n)).write_text(val + "\n")
        (chip / ("pwm%d_enable" % n)).write_text("1\n")
        (chip / ("fan%d_input" % n)).write_text("1500\n")
    fconf = tmp / "fan.conf"
    fconf.write_text("FAN_PATH=auto\nFAN_MODE=max\nFAN_PWM=50\nFAN_CHANNELS=3\n")
    fenv = dict(os.environ, BEE_UNDERVOLT_CONF=fconf.as_posix(),
                V100_FAN_SYSFS_ROOT=fakeroot.as_posix(),
                V100_FAN_SMI="/nonexistent/nvidia-smi",
                V100_FAN_DISCOVER_TEST_SECS="0.05")
    r = subprocess.run([bash, str(FANMAX), "--discover", "--dry-run"],
                       capture_output=True, text=True, env=fenv)
    check("fan discovery --dry-run rc 0", r.returncode == 0, r.stdout + r.stderr)
    check("fan discovery finds platform f71882fg channels",
          "pwm1" in r.stdout and "pwm2" in r.stdout and "selected mapping" in r.stdout, r.stdout)
    check("fan discovery --dry-run does not change config",
          fconf.read_text() == "FAN_PATH=auto\nFAN_MODE=max\nFAN_PWM=50\nFAN_CHANNELS=3\n", fconf.read_text())
    check("fan discovery restores original PWM after probe",
          (chip / "pwm1").read_text().strip() == "128" and (chip / "pwm2").read_text().strip() == "128",
          (chip / "pwm1").read_text())
    r = subprocess.run([bash, str(FANMAX), "--discover", "--no-thermal"],
                       capture_output=True, text=True, env=fenv)
    check("fan discovery persists mapping rc 0", r.returncode == 0, r.stdout + r.stderr)
    ftxt = fconf.read_text()
    check("fan discovery writes FAN_PATH + FAN_PWM_CHANNELS and preserves FAN_MODE",
          "FAN_PATH=" in ftxt and "f71882fg.656" in ftxt and "FAN_PWM_CHANNELS=1,2" in ftxt
          and "FAN_MODE=max" in ftxt, ftxt)
    check("fan discovery applies/verifies resolved max duty 255 (ignores FAN_PWM=50)",
          "verified pwm1=255" in r.stdout and "verified pwm2=255" in r.stdout
          and (chip / "pwm1").read_text().strip() == "255" and (chip / "pwm2").read_text().strip() == "255",
          r.stdout + r.stderr)
    check("fan discovery creates config backup", bool(list(tmp.glob("fan.conf.bak-fan-*"))))
    # generic hwmon (non-f71882fg) is also discovered only when explicitly scanned by discovery
    genroot = tmp / "gensys"
    gchip = genroot / "class" / "hwmon" / "hwmon7"
    gchip.mkdir(parents=True)
    (gchip / "name").write_text("nct6775\n")
    (gchip / "pwm1").write_text("100\n")
    (gchip / "pwm1_enable").write_text("1\n")
    (gchip / "fan1_input").write_text("900\n")
    gconf = tmp / "gen.conf"
    gconf.write_text("FAN_PATH=auto\nFAN_PWM=217\n")
    genv = dict(os.environ, BEE_UNDERVOLT_CONF=gconf.as_posix(),
                V100_FAN_SYSFS_ROOT=genroot.as_posix(),
                V100_FAN_SMI="/nonexistent/nvidia-smi",
                V100_FAN_DISCOVER_TEST_SECS="0.05")
    r = subprocess.run([bash, str(FANMAX), "--discover", "--dry-run", "--no-thermal"],
                       capture_output=True, text=True, env=genv)
    check("fan discovery scans generic hwmon pwm", r.returncode == 0 and "pwm1" in r.stdout
          and "hwmon7" in r.stdout, r.stdout + r.stderr)
    # apply mode honors explicit manual path + custom FAN_MODE=FAN_PWM
    mconf = tmp / "manual.conf"
    mconf.write_text("FAN_PATH=%s\nFAN_MODE=custom\nFAN_PWM=200\nFAN_PWM_CHANNELS=2,1\n" % chip.as_posix())
    r = subprocess.run([bash, str(FANMAX)], capture_output=True, text=True,
                       env=dict(os.environ, BEE_UNDERVOLT_CONF=mconf.as_posix()))
    check("fan-max apply manual path custom mode selected channels",
          r.returncode == 0 and (chip / "pwm1").read_text().strip() == "200"
          and (chip / "pwm2").read_text().strip() == "200", r.stdout + r.stderr)
    # fan-max normal modes: quiet=217, max=255, custom=clamped raw, invalid->quiet
    def run_fanmax_conf(text):
        c = tmp / "fm.conf"
        c.write_text(text)
        return subprocess.run([bash, str(FANMAX)], capture_output=True, text=True,
                              env=dict(os.environ, BEE_UNDERVOLT_CONF=c.as_posix()))
    r = run_fanmax_conf("FAN_PATH=%s\nFAN_MODE=quiet\nFAN_PWM=50\nFAN_CHANNELS=2\n" % chip.as_posix())
    check("fan-max quiet mode = 217 (ignores FAN_PWM)",
          r.returncode == 0 and (chip / "pwm1").read_text().strip() == "217"
          and (chip / "pwm2").read_text().strip() == "217", r.stderr)
    r = run_fanmax_conf("FAN_PATH=%s\nFAN_MODE=max\nFAN_PWM=50\nFAN_CHANNELS=2\n" % chip.as_posix())
    check("fan-max max mode = 255 (full speed)",
          r.returncode == 0 and (chip / "pwm1").read_text().strip() == "255"
          and (chip / "pwm2").read_text().strip() == "255", r.stderr)
    r = run_fanmax_conf("FAN_PATH=%s\nFAN_MODE=custom\nFAN_PWM=128\nFAN_CHANNELS=2\n" % chip.as_posix())
    check("fan-max custom mode uses FAN_PWM",
          r.returncode == 0 and (chip / "pwm1").read_text().strip() == "128"
          and (chip / "pwm2").read_text().strip() == "128", r.stderr)
    r = run_fanmax_conf("FAN_PATH=%s\nFAN_MODE=custom\nFAN_PWM=999\nFAN_CHANNELS=2\n" % chip.as_posix())
    check("fan-max custom PWM clamps >255 to 255",
          r.returncode == 0 and (chip / "pwm1").read_text().strip() == "255"
          and (chip / "pwm2").read_text().strip() == "255", r.stderr)
    r = run_fanmax_conf("FAN_PATH=%s\nFAN_MODE=turbo\nFAN_PWM=50\nFAN_CHANNELS=2\n" % chip.as_posix())
    check("fan-max invalid mode falls back quiet 217 with warning",
          r.returncode == 0 and (chip / "pwm1").read_text().strip() == "217"
          and "unknown FAN_MODE" in r.stderr, r.stderr)
    r = run_fanmax_conf("FAN_PATH=%s\nFAN_MODE=custom\nFAN_PWM=0\nFAN_CHANNELS=2\n" % chip.as_posix())
    check("fan-max explicit custom 0 allowed with warning",
          r.returncode == 0 and (chip / "pwm1").read_text().strip() == "0"
          and "still forces 255" in r.stderr, r.stderr)
    # no controllable fan controller -> clean skip + persisted FAN_PATH=skip
    emptyroot = tmp / "emptysys"
    emptyroot.mkdir()
    nconf = tmp / "none.conf"
    nconf.write_text("FAN_PATH=auto\nFAN_PWM=217\n")
    nenv = dict(os.environ, BEE_UNDERVOLT_CONF=nconf.as_posix(),
                V100_FAN_SYSFS_ROOT=emptyroot.as_posix(),
                V100_FAN_SMI="/nonexistent/nvidia-smi")
    r = subprocess.run([bash, str(FANMAX), "--discover", "--dry-run"],
                       capture_output=True, text=True, env=nenv)
    check("fan discovery no controller skips cleanly",
          r.returncode == 0 and "No controllable PWM fan channels found" in r.stdout
          and "DRY-RUN: would persist FAN_PATH=skip" in r.stdout, r.stdout + r.stderr)
    r = subprocess.run([bash, str(FANMAX), "--discover", "--no-thermal"],
                       capture_output=True, text=True, env=nenv)
    check("fan discovery no controller persists FAN_PATH=skip",
          r.returncode == 0 and "FAN_PATH=skip" in nconf.read_text(), r.stdout + r.stderr + nconf.read_text())


def main():
    with tempfile.TemporaryDirectory(prefix="undervolta-test-") as td:
        tmp = Path(td)
        test_ascii_lf()
        test_python_compile()
        test_guard_units(tmp)
        test_install_preflight_contract(tmp)
        test_deadman(tmp)
        test_units_and_install_text()
        test_shell(shutil.which("bash"), tmp)
    print("\n%d checks, %d failed" % (checks, len(failures)))
    if failures:
        print("FAILED: " + ", ".join(failures))
        return 1
    print("ALL OFFLINE CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
