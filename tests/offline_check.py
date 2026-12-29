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
UNITS = [
    SCRIPTS / "v100-vfe-undervolt.service",
    SCRIPTS / "systemd" / "v100-dual-protection.service",
    SCRIPTS / "systemd" / "v100-dual-health.service",
    SCRIPTS / "systemd" / "v100-deadman.service",
    SCRIPTS / "systemd" / "v100-deadman.timer",
]
OWNED_TEXT = [
    GUARD, DEADMAN, INJECTOR, FANMAX, CONF_EX, INSTALL,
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

    fake_csv = (
        "0, Tesla V100-PCIE-16GB, GPU-aaa, 00000000:02:00.0\n"
        "1, Tesla V100-PCIE-16GB, GPU-bbb, 00000000:03:00.0\n"
        "2, GeForce RTX 4090, GPU-ccc, 00000000:04:00.0\n"
        "3, Tesla V100-SXM2-16GB, GPU-ddd, 0000:0A:00.0\n"
    )
    g.run = lambda args, timeout=3.0: SimpleNamespace(returncode=0, stdout=fake_csv, stderr="")
    g.GPU_NAME_MATCH = "V100"
    g._CFG["GPU_COUNT"] = "0"
    seen = g.detect_gpus()
    check("guard detect_gpus count filters non-V100", len(g.GPUS) == 3, repr(list(g.GPUS)))
    check("guard detect_gpus labels include name+bdf",
          g.GPUS.get("GPU-aaa") == "GPU0 Tesla V100-PCIE-16GB (0000:02:00.0)",
          repr(g.GPUS.get("GPU-aaa")))
    check("guard detect_gpus normalizes uppercase BDF",
          any("(0000:0a:00.0)" in v for v in g.GPUS.values()), repr(g.GPUS))
    g._CFG["GPU_COUNT"] = "4"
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

    # CLI dry-run: no GPU calls, no state dir created, correct messaging.
    dry_state = tmp / "dry-state"
    env = dict(os.environ, BEE_UNDERVOLT_CONF=str(conf), V100_GUARD_STATE_DIR=str(dry_state),
               V100_GUARD_LOG=str(tmp / "guard.log"), V100_GUARD_EMERG_DIR=str(tmp / "emerg"))
    r = subprocess.run([sys.executable, str(GUARD), "--dry-run"], capture_output=True, text=True, env=env)
    check("guard --dry-run rc 0", r.returncode == 0, r.stderr)
    check("guard --dry-run prints summary", "UnderVolta guard dry-run" in r.stdout and "host stays up" in r.stdout, r.stdout[:200])
    check("guard --dry-run no 'full poweroff' text", "full poweroff" not in r.stdout.lower())
    check("guard --dry-run writes no state", not dry_state.exists())
    r = subprocess.run([sys.executable, str(GUARD), "--help"], capture_output=True, text=True, env=env)
    check("guard --help rc 0", r.returncode == 0 and "--dry-run" in r.stdout)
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

    # config example parses cleanly in the guard parser (no hardcoded-breakage)
    g2 = load_module("ut_guard_ex", GUARD, {"BEE_UNDERVOLT_CONF": str(CONF_EX),
                                             "V100_GUARD_STATE_DIR": str(tmp / "s2")})
    check("conf example POWER_CAP_W", g2.POWER_MAX == 200, repr(g2.POWER_MAX))
    check("conf example FAN_PATH auto", g2._CFG.get("FAN_PATH") == "auto", repr(g2._CFG.get("FAN_PATH")))
    check("conf example GPU_COUNT int 0", g2._cfg_int("GPU_COUNT", -1) == 0)
    check("conf example STOP_UNITS 3", len(g2.STOP_UNITS) == 3, repr(g2.STOP_UNITS))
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
    gpus = [
        {"index": "0", "name": "Tesla V100-PCIE-16GB", "vbios_version": "88.00.8D.00.08",
         "pci.bus_id": "00000000:02:00.0", "uuid": "GPU-aaa"},
        {"index": "1", "name": "Tesla V100-PCIE-16GB", "vbios_version": "88.00.4F.00.04",
         "pci.bus_id": "00000000:03:00.0", "uuid": "GPU-bbb"},
    ]
    try:
        plan = bu.plan_payloads(gpus, manifest, pdir, 200, 300)
        names = [Path(p["src"]).name for p in plan]
        check("preflight mixed vBIOS matches per GPU",
              names == ["gpu0_vfe_plus200.bin", "gpu1_vfe_plus300.bin"], repr(names))
        check("preflight normalizes BDFs", [p["bdf"] for p in plan] == ["0000:02:00.0", "0000:03:00.0"])
    except Exception as err:
        check("preflight mixed vBIOS matches per GPU", False, str(err))
    bad = [dict(gpus[0], vbios_version="99.99.99.99")]
    try:
        bu.plan_payloads(bad, manifest, pdir, 200, 300)
        check("preflight unknown vBIOS fails closed", False, "no exception")
    except bu.UndervoltError as err:
        check("preflight unknown vBIOS fails closed",
              "no payload for GPU0" in str(err) and "99.99.99.99" in str(err), str(err))
    custom = tmp / "custom_payload.bin"
    custom.write_bytes(b"X" * 4096)
    try:
        plan = bu.plan_payloads(bad, manifest, pdir, 200, 300, gpu0_payload=str(custom))
        check("preflight explicit payload allows unknown vBIOS",
              len(plan) == 1 and plan[0]["explicit"] and Path(plan[0]["src"]) == custom.resolve())
    except Exception as err:
        check("preflight explicit payload allows unknown vBIOS", False, str(err))
    try:
        bu.plan_payloads(gpus, manifest, pdir, 0, 300)
        check("preflight rejects non-positive offset", False, "no exception")
    except bu.UndervoltError as err:
        check("preflight rejects non-positive offset", "positive" in str(err), str(err))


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
                  "v100-fan-max.sh"):
        check("install.sh handles %s" % token, token in inst)
    check("install.sh preflights vBIOS before installing anything",
          "preflight: checking each GPU vBIOS" in inst
          and inst.index("preflight: checking each GPU vBIOS") < inst.index("install -d /etc/v100"))
    check("install.sh preflight uses per-GPU manifest matching",
          "plan_payloads(gpus, manifest" in inst and "parse_manifest" in inst)
    try:
        pre = inst.split("<<'PY'\n", 1)[1].split("\nPY\nthen", 1)[0]
        compile(pre, "install.sh:preflight", "exec")
        check("install.sh preflight Python compiles", "sys.dont_write_bytecode = True" in pre)
    except Exception as err:
        check("install.sh preflight Python compiles", False, str(err))
    usage_txt = inst.split("usage() {", 1)[1].split("cat <<'EOF'\n", 1)[1].split("\nEOF", 1)[0]
    check("install.sh usage has no leaked shell line", "set -euo" not in usage_txt and "Options:" in usage_txt)
    # No hardcoded GPU UUIDs or specific BDF assumptions in runtime files.
    for p in [GUARD, DEADMAN, INJECTOR, FANMAX, INSTALL] + UNITS:
        t = p.read_text()
        bad_uuid = "GPU-" in t or "gpu-" in t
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
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        r = subprocess.run([bash, str(INSTALL), "--no-apply"], capture_output=True, text=True)
        check("install.sh requires root", r.returncode == 1 and "root" in r.stderr, r.stderr)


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
