#!/usr/bin/env python3
"""Offline stdlib-only tests for scripts/bee-undervolt helper logic.

No GPU, root, systemd or nvidia-smi required. Run with:
  python -m unittest discover -s tests -p "test_bee_undervolt.py" -v
"""
import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "bee-undervolt"
CUDA_SRC = REPO / "scripts" / "stress" / "bee_gpu_stress.cu"
GENERATOR = REPO / "tools" / "build_vfe_payload.py"
_FIXTURE_ENV = os.environ.get("UNDERVOLTA_FIXTURE_DIR", "").strip()
FIXTURE_DIR = Path(_FIXTURE_ENV) if _FIXTURE_ENV else (Path(__file__).resolve().parent / "fixtures")
HAVE_FIXTURES = (FIXTURE_DIR / "gpu0_vbios_backup.rom").is_file() and \
                (FIXTURE_DIR / "gpu1_vbios_backup.rom").is_file() and \
                (FIXTURE_DIR / "undervolt_payloads").is_dir()


def _ns(returncode=0, stdout="", stderr=""):
    return types.SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


def load_module():
    loader = importlib.machinery.SourceFileLoader("bee_undervolt_script", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class BeeUndervoltTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_module()

    def test_files_ascii_and_lf(self):
        for path in (SCRIPT, CUDA_SRC, GENERATOR, Path(__file__)):
            data = path.read_bytes()
            self.assertFalse(any(b > 127 for b in data), "non-ASCII byte in %s" % path)
            self.assertNotIn(b"\r", data, "CR byte in %s" % path)

    def test_norm_bdf(self):
        nb = self.mod.norm_bdf
        self.assertEqual(nb("00000000:02:00.0"), "0000:02:00.0")
        self.assertEqual(nb("0000:03:00.0"), "0000:03:00.0")
        self.assertEqual(nb(" 0000:0A:00.0 "), "0000:0a:00.0")
        self.assertEqual(nb("0000:2:0.0"), "0000:02:00.0")
        self.assertEqual(nb("02:00.0"), "0000:02:00.0")
        self.assertEqual(nb("0000:02:00.0"), "0000:02:00.0")
        self.assertEqual(nb("bogus"), "bogus")

    def test_parse_manifest(self):
        text = "\n".join([
            "VBIOS\tOFFSET\tGPU_HINT\tFILE\tSHA256\tBYTES",
            "# comment",
            "88.00.8d.00.08\t200\t0\tgpu0_vfe_plus200.bin\tABCD\t339968",
            "",
            "88.00.4F.00.04\t300\t1\tgpu1_vfe_plus300.bin\tef01\t327680",
            "bad\tline\twith\ttoo\tfew",
            "88.00.00.00.00\tnotanint\t0\tx.bin\tab\t10",
        ])
        m = self.mod.parse_manifest(text)
        self.assertEqual(len(m), 2)
        self.assertEqual(m[("88.00.8D.00.08", 200, "0")], ("gpu0_vfe_plus200.bin", "abcd", 339968))
        self.assertEqual(m[("88.00.4F.00.04", 300, "1")], ("gpu1_vfe_plus300.bin", "ef01", 327680))

    def test_match_payload_prefers_hint_then_fallback(self):
        mp = self.mod.match_payload
        manifest = {
            ("88.00.8D.00.08", 300, "0"): ("a.bin", "aa", 1),
            ("88.00.8D.00.08", 300, "1"): ("b.bin", "bb", 2),
            ("88.00.4F.00.04", 300, "1"): ("c.bin", "cc", 3),
        }
        self.assertEqual(mp(manifest, "88.00.8d.00.08", 300, 1), ("b.bin", "bb", 2))
        self.assertEqual(mp(manifest, "88.00.8D.00.08", 300, 0), ("a.bin", "aa", 1))
        # no exact hint -> first matching entry (dict insertion order)
        self.assertEqual(mp(manifest, "88.00.8D.00.08", 300, 7), ("a.bin", "aa", 1))
        self.assertIsNone(mp(manifest, "88.00.8D.00.08", 200, 0))
        self.assertIsNone(mp(manifest, "dead.beef", 300, 0))

    def _make_payload(self, root, name, content):
        p = root / name
        p.write_bytes(content)
        return p, hashlib.sha256(content).hexdigest(), len(content)

    def test_plan_payloads_explicit_and_ordering(self):
        mod = self.mod
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            p0, sha0, sz0 = self._make_payload(root, "gpu0_vfe_plus200.bin", b"GPU0PAYLOAD")
            p1, sha1, sz1 = self._make_payload(root, "gpu1_vfe_plus300.bin", b"GPU1PAYLOAD!")
            manifest = {
                ("88.00.8D.00.08", 200, "0"): (p0.name, sha0, sz0),
                ("88.00.4F.00.04", 300, "1"): (p1.name, sha1, sz1),
            }
            gpus = [
                {"index": "1", "name": "Tesla V100-PCIE-16GB", "vbios_version": "88.00.4F.00.04",
                 "pci.bus_id": "00000000:03:00.0"},
                {"index": "0", "name": "Tesla V100-PCIE-16GB", "vbios_version": "88.00.8D.00.08",
                 "pci.bus_id": "00000000:02:00.0"},
            ]
            plan = mod.plan_payloads(gpus, manifest, root, 200, 300,
                                     gpu0_payload=str(p0), gpu1_payload=str(p1))
            self.assertEqual([p["idx"] for p in plan], [0, 1])
            self.assertEqual(plan[0]["bdf"], "0000:02:00.0")
            self.assertEqual(plan[0]["dest_name"], "gpu0_vfe_plus200.bin")
            self.assertEqual(plan[1]["dest_name"], "gpu1_vfe_plus300.bin")
            self.assertIsNone(plan[1]["sha"])
            # a user payload file whose name lacks the gpu prefix gets one
            custom = root / "custom.bin"
            custom.write_bytes(b"GPU1PAYLOAD!")
            plan = mod.plan_payloads(gpus, manifest, root, 200, 300,
                                     gpu0_payload=str(p0), gpu1_payload=str(custom))
            self.assertEqual(plan[1]["dest_name"], "gpu1_custom.bin")
            self.assertTrue(plan[1]["explicit"])

    def test_plan_payloads_errors(self):
        mod = self.mod
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            p0, sha0, sz0 = self._make_payload(root, "p0.bin", b"payload")
            manifest = {}
            gpu = {"index": "0", "name": "Tesla V100-PCIE-16GB", "vbios_version": "88.00.8D.00.08",
                   "pci.bus_id": "00000000:02:00.0"}
            # no payload for this GPU
            with self.assertRaises(mod.UndervoltError) as cm:
                mod.plan_payloads([gpu], manifest, root, 200, 300)
            self.assertIn("no payload for GPU0", str(cm.exception))
            # non-V100
            bad = dict(gpu, name="GeForce RTX 4090")
            with self.assertRaises(mod.UndervoltError):
                mod.plan_payloads([bad], manifest, root, 200, 300, gpu0_payload=str(p0))
            # non-positive offset
            with self.assertRaises(mod.UndervoltError):
                mod.plan_payloads([gpu], manifest, root, 0, 300, gpu0_payload=str(p0))
            with self.assertRaises(mod.UndervoltError):
                mod.plan_payloads([gpu], manifest, root, 200, -5, gpu0_payload=str(p0))
            # explicit missing / empty
            with self.assertRaises(mod.UndervoltError):
                mod.plan_payloads([gpu], manifest, root, 200, 300, str(root / "missing.bin"))
            empty = root / "empty.bin"
            empty.write_bytes(b"")
            with self.assertRaises(mod.UndervoltError):
                mod.plan_payloads([gpu], manifest, root, 200, 300, str(empty))
            # too many GPUs / non-contiguous indices
            many = [dict(gpu, index=str(i)) for i in range(5)]
            with self.assertRaises(mod.UndervoltError):
                mod.plan_payloads(many, manifest, root, 200, 300)
            gap = [gpu, dict(gpu, index="2", pci_bus_id="00000000:04:00.0")]
            with self.assertRaises(mod.UndervoltError):
                mod.plan_payloads(gap, manifest, root, 200, 300)
            # no GPUs
            with self.assertRaises(mod.UndervoltError):
                mod.plan_payloads([], manifest, root, 200, 300)

    def test_render_conf(self):
        mod = self.mod
        template = "\n".join([
            "# template",
            "GPU0_BDF=0000:00:00.0",
            "GPU0_PAYLOAD=/old/p0.bin",
            "GPU1_BDF=0000:00:01.0",
            "GPU2_BDF=0000:00:02.0",
            "GPU2_PAYLOAD=/old/p2.bin",
            "GPU3_BDF=0000:00:03.0",
            "GPU_COUNT=0   # 0 = any",
            "NVIDIA_SMI=/usr/bin/nvidia-smi",
            "CUSTOM_KEY=value",
        ])
        lines = mod.parse_conf_template(template)
        self.assertEqual(lines["GPU_COUNT"], "0   # 0 = any")
        lines["GPU0_BDF"] = "0000:02:00.0"
        lines["GPU0_PAYLOAD"] = "/etc/v100/gpu0_vfe_plus200.bin"
        lines["GPU1_BDF"] = "0000:03:00.0"
        lines["GPU1_PAYLOAD"] = "/etc/v100/gpu1_vfe_plus300.bin"
        text = mod.render_conf(lines, 2, "2026-01-01T00:00:00Z")
        out = mod.parse_conf_template(text)
        self.assertTrue(text.startswith("# Auto-generated by bee-undervolt autoconfig on 2026-01-01T00:00:00Z\n"))
        self.assertTrue(text.endswith("\n"))
        self.assertEqual(out["GPU_COUNT"], "2")
        self.assertEqual(out["GPU0_BDF"], "0000:02:00.0")
        self.assertEqual(out["GPU1_PAYLOAD"], "/etc/v100/gpu1_vfe_plus300.bin")
        self.assertNotIn("GPU2_BDF", out)
        self.assertNotIn("GPU2_PAYLOAD", out)
        self.assertNotIn("GPU2_OFFSET", out)
        self.assertNotIn("GPU3_BDF", out)
        # GPUx_OFFSET lines are rendered and stale slots removed
        lines["GPU0_OFFSET"] = "100"
        lines["GPU1_OFFSET"] = "150"
        lines["GPU2_OFFSET"] = "999"
        text = mod.render_conf(lines, 2, "2026-01-01T00:00:00Z")
        out = mod.parse_conf_template(text)
        self.assertEqual(out["GPU0_OFFSET"], "100")
        self.assertEqual(out["GPU1_OFFSET"], "150")
        self.assertNotIn("GPU2_OFFSET", out)
        keys = [ln.split("=", 1)[0] for ln in text.splitlines() if "=" in ln]
        self.assertLess(keys.index("GPU0_PAYLOAD"), keys.index("GPU0_OFFSET"))
        self.assertLess(keys.index("GPU0_OFFSET"), keys.index("GPU1_BDF"))
        self.assertEqual(out["POWER_CAP_W"], "200")
        self.assertEqual(out["SM_CLOCK_LOCK"], "1380,1380")
        self.assertEqual(out["CUSTOM_KEY"], "value")
        keys = [ln.split("=", 1)[0] for ln in text.splitlines() if "=" in ln]
        self.assertLess(keys.index("GPU0_BDF"), keys.index("GPU1_BDF"))
        self.assertLess(keys.index("GPU1_PAYLOAD"), keys.index("POWER_CAP_W"))
        self.assertTrue(keys.index("CUSTOM_KEY") > keys.index("NVIDIA_SMI"))

    def test_load_conf_and_write_atomic(self):
        mod = self.mod
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            conf = root / "sub" / "undervolt.conf"
            old = mod.CONF
            try:
                mod.CONF = conf
                self.assertEqual(mod.load_conf(), {})
                mod.write_atomic(conf, "A=1\nB=two\n")
                self.assertEqual(mod.load_conf(), {"A": "1", "B": "two"})
                leftovers = [p.name for p in conf.parent.iterdir() if p.name != conf.name]
                self.assertEqual(leftovers, [])
            finally:
                mod.CONF = old

    def test_merge_ecc_baseline(self):
        mod = self.mod
        gpus = [{"index": "0", "uuid": "GPU-aaaa"}, {"index": "1", "uuid": "GPU-bbbb"}]
        # order: vol_corr, vol_uncorr, agg_corr, agg_uncorr, retired_s, retired_d, pending
        current = {
            "0": ["1", "0", "5", "0", "0", "0", "No"],
            "1": ["2", "0", "7", "0", "1", "0", "Yes"],
        }
        guard_baseline = {
            "GPU-aaaa": {"vol_corr": 0, "vol_uncorr": 0, "agg_corr": 1, "agg_uncorr": 0,
                         "retired_s": 0, "retired_d": 0, "pending": False},
            "GPU-bbbb": {"vol_corr": 2, "vol_uncorr": 0, "agg_corr": 7, "agg_uncorr": 0,
                         "retired_s": 1, "retired_d": 0, "pending": True},
        }
        eff = mod.merge_ecc_baseline(current, gpus, guard_baseline)
        # GPU0: errors occurred since guard baseline -> lowered baseline catches them
        self.assertEqual(eff["0"][0], "0")
        self.assertEqual(eff["0"][2], "1")
        # GPU1: pre-existing counters stay at current value (no false fault)
        self.assertEqual(eff["1"][0], "2")
        self.assertEqual(eff["1"][2], "7")
        self.assertEqual(eff["1"][4], "1")
        self.assertEqual(eff["1"][6], "Yes")
        # input must not be mutated
        self.assertEqual(current["0"][0], "1")
        # guard baseline with higher counters (ecc cleared) uses current value
        gb2 = {"GPU-aaaa": {"vol_corr": 9, "vol_uncorr": 0, "agg_corr": 9, "agg_uncorr": 0,
                            "retired_s": 0, "retired_d": 0, "pending": False}}
        eff2 = mod.merge_ecc_baseline(current, gpus, gb2)
        self.assertEqual(eff2["0"][0], "1")
        self.assertEqual(eff2["0"][2], "5")
        # standby / non-dict baseline is ignored
        eff3 = mod.merge_ecc_baseline(current, gpus, {"standby": True})
        self.assertEqual(eff3["0"], current["0"])

    def test_parse_verify_line(self):
        mod = self.mod
        line = 'BEE_STRESS_JSON {"device":0,"mode":"verify","ok":true,"mem_errors":0}'
        self.assertEqual(mod.parse_verify_line("noise\n" + line + "\n"),
                         {"device": 0, "mode": "verify", "ok": True, "mem_errors": 0})
        self.assertIsNone(mod.parse_verify_line("BEE_STRESS_JSON not-json"))
        self.assertIsNone(mod.parse_verify_line(None))
        self.assertIsNone(mod.parse_verify_line(""))

    def test_run_timeout_and_missing_binary(self):
        mod = self.mod
        p = mod.run([sys.executable, "-c", "import time; time.sleep(5)"], timeout=0.2)
        self.assertEqual(p.returncode, 124)
        self.assertIn("timeout", p.stderr)
        p = mod.run(["definitely-not-a-real-binary-xyz"], timeout=1)
        self.assertEqual(p.returncode, 127)

    def test_stress_cu_contract_strings(self):
        src = CUDA_SRC.read_text()
        for token in ("BEE_STRESS_JSON", "tc_hash", "fp64_hash", "mem_hash", "mem_errors",
                      "--mode", "--workload", "--iters", "k_mem_check_rev", "k_mem_fill_inv"):
            self.assertIn(token, src)
        self.assertNotIn("#include <thread>", src)
        self.assertNotIn("cudaHostAlloc", src)

    def test_parser_conservative_defaults_and_flags(self):
        mod = self.mod
        # round 3: uniform default floor +100 for every GPU (GPU numbering says nothing about silicon)
        self.assertEqual(mod.DEFAULT_GPU0_OFFSET, 100)
        self.assertEqual(mod.DEFAULT_GPU1_OFFSET, 100)
        self.assertEqual(mod.CALIBRATE_DEFAULT_START, 100)
        self.assertEqual(mod.CALIBRATE_DEFAULT_MAX, 250)
        ap = mod.build_parser()
        a = ap.parse_args(["autoconfig"])
        self.assertEqual(a.gpu0_offset, 100)
        self.assertEqual(a.gpu1_offset, 100)
        self.assertEqual(a.gpu0_payload, "")
        self.assertEqual(a.gpu0_dump, "")
        self.assertEqual(a.gpu1_dump, "")
        a = ap.parse_args(["autoconfig", "--gpu0-offset", "200", "--gpu1-offset", "300",
                           "--gpu0-dump", "d0.rom", "--gpu1-payload", "p1.bin",
                           "--gpu2-payload", "p2.bin", "--gpu3-dump", "d3.rom"])
        self.assertEqual(a.gpu0_offset, 200)
        self.assertEqual(a.gpu1_offset, 300)
        self.assertEqual(a.gpu0_dump, "d0.rom")
        self.assertEqual(a.gpu1_payload, "p1.bin")
        self.assertEqual(a.gpu2_payload, "p2.bin")
        self.assertEqual(a.gpu3_dump, "d3.rom")
        a = ap.parse_args(["persist"])
        self.assertIs(a.func, mod.cmd_persist)
        self.assertEqual(mod.PERSIST_UNITS, [
            "v100-vfe-undervolt.service", "v100-dual-protection.service",
            "v100-dual-health.service", "v100-deadman.timer"])
        # calibrate parser defaults and options
        a = ap.parse_args(["calibrate"])
        self.assertIs(a.func, mod.cmd_calibrate)
        self.assertEqual(a.start_offset, 100)
        self.assertEqual(a.max_offset, 250)
        self.assertEqual(a.step, 50)
        self.assertEqual(a.probe_seconds, 15.0)
        self.assertEqual(a.soak_seconds, 300.0)
        self.assertEqual(a.backoff, 50)
        self.assertEqual(a.plateau_w, 2.5)
        self.assertFalse(a.dry_run)
        a = ap.parse_args(["calibrate", "--start-offset", "120", "--max-offset", "450",
                           "--step", "75", "--probe-seconds", "5", "--soak-seconds", "300",
                           "--backoff", "25", "--plateau-w", "3", "--dry-run",
                           "--gpu0-dump", "d0.rom", "--gpu1-dump", "d1.rom"])
        self.assertEqual((a.start_offset, a.max_offset, a.step, a.probe_seconds, a.soak_seconds),
                         (120, 450, 75, 5.0, 300.0))
        self.assertEqual((a.backoff, a.plateau_w, a.dry_run), (25, 3.0, True))
        self.assertEqual((a.gpu0_dump, a.gpu1_dump), ("d0.rom", "d1.rom"))

    def test_plan_payloads_fail_closed_without_shipped_bins(self):
        mod = self.mod
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            gpu = {"index": "0", "name": "Tesla V100-PCIE-16GB", "vbios_version": "88.00.8D.00.08",
                   "pci.bus_id": "00000000:02:00.0"}
            manifest = {("88.00.8D.00.08", 20, "0"): ("gpu0_vfe_plus20.bin", "aa" * 32, 10)}
            with self.assertRaises(mod.UndervoltError) as cm:
                mod.plan_payloads([gpu], manifest, root, 20, 35)
            msg = str(cm.exception)
            self.assertIn("does not ship prebuilt binary payloads", msg)
            self.assertIn("build_vfe_payload.py", msg)
            self.assertIn("--gpu0-dump", msg)
            # Even if a stale prebuilt .bin exists, the CLI ignores manifests for payloads
            stray = root / "gpu0_vfe_plus20.bin"
            stray.write_bytes(b"STALEBIN")
            with self.assertRaises(mod.UndervoltError):
                mod.plan_payloads([gpu], manifest, root, 20, 35)
            stray.unlink()
            # No manifest entries at all: fail closed with clear own-dump guidance
            with self.assertRaises(mod.UndervoltError) as cm:
                mod.plan_payloads([gpu], {}, root, 20, 35)
            msg = str(cm.exception)
            self.assertIn("no payload for GPU0", msg)
            self.assertIn("build_vfe_payload.py", msg)
            self.assertIn("--gpu0-payload", msg)
            self.assertIn("--gpu0-dump", msg)
            # A manifest metadata row with a matching name must NOT be used as a payload
            stray_file = root / "gpu0_vfe_plus20.bin"
            stray_file.write_bytes(b"PREBUILT")
            try:
                with self.assertRaises(mod.UndervoltError) as cm:
                    mod.plan_payloads([gpu], manifest, root, 20, 35)
                self.assertIn("does not ship prebuilt binary payloads", str(cm.exception))
            finally:
                stray_file.unlink()
            # Explicit user payload works even with an empty/missing manifest
            pay = root / "gpu0_vfe_plus20.bin"
            pay.write_bytes(b"USERPAYLOAD")
            plan = mod.plan_payloads([gpu], {}, root, 20, 35, gpu0_payload=str(pay))
            self.assertEqual(plan[0]["idx"], 0)
            self.assertEqual(plan[0]["offset"], 20)
            self.assertTrue(plan[0]["explicit"])
            self.assertEqual(plan[0]["dest_name"], "gpu0_vfe_plus20.bin")
            # GPU2/3 explicit payloads are supported through the extended planner
            gpus2 = [gpu, dict(gpu, index="1", pci_bus_id="00000000:03:00.0"),
                     dict(gpu, index="2", pci_bus_id="00000000:04:00.0")]
            pay2 = root / "third.bin"
            pay2.write_bytes(b"THIRDPAYLOAD")
            plan = mod.plan_payloads(gpus2, {}, root, 20, 35,
                                     gpu0_payload=str(pay), gpu1_payload=str(pay),
                                     gpu2_payload=str(pay2))
            self.assertEqual([p["offset"] for p in plan], [20, 35, 35])
            self.assertEqual(plan[2]["dest_name"], "gpu2_third.bin")

    def test_find_payload_builder(self):
        mod = self.mod
        old = os.environ.pop(mod.PAYLOAD_BUILDER_ENV, None)
        try:
            found = mod.find_payload_builder()
            self.assertIsNotNone(found)
            self.assertEqual(Path(found).resolve(), GENERATOR.resolve())
            with tempfile.TemporaryDirectory() as td:
                fake = Path(td) / "my_builder.py"
                fake.write_text("# fake\n")
                os.environ[mod.PAYLOAD_BUILDER_ENV] = str(fake)
                self.assertEqual(mod.find_payload_builder(), fake.resolve())
        finally:
            os.environ.pop(mod.PAYLOAD_BUILDER_ENV, None)
            if old is not None:
                os.environ[mod.PAYLOAD_BUILDER_ENV] = old

    def test_build_payloads_from_dumps_errors(self):
        mod = self.mod
        gpu = {"index": "0", "name": "Tesla V100-PCIE-16GB", "vbios_version": "88.00.8D.00.08",
               "pci.bus_id": "00000000:02:00.0"}
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with self.assertRaises(mod.UndervoltError) as cm:
                mod.build_payloads_from_dumps([gpu], {0: str(root / "nope.rom")}, {0: 20}, root)
            self.assertIn("not found", str(cm.exception))
            with self.assertRaises(mod.UndervoltError) as cm:
                mod.build_payloads_from_dumps([gpu], {0: str(root / "nope.rom")}, {0: 20}, root,
                                              builder_path=str(root / "missing_builder.py"))
            self.assertIn("payload generator", str(cm.exception))

    @unittest.skipUnless(HAVE_FIXTURES, "offline VBIOS/payload fixtures not present")
    def test_build_payloads_from_dumps_real_fixture(self):
        mod = self.mod
        gpu = {"index": "0", "name": "Tesla V100-PCIE-16GB", "vbios_version": "88.00.4F.00.04",
               "pci.bus_id": "00000000:03:00.0"}
        dump = str(FIXTURE_DIR / "gpu1_vbios_backup.rom")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out = mod.build_payloads_from_dumps([gpu], {0: dump}, {0: 35}, root)
            got = out[0].read_bytes()
            exp = (FIXTURE_DIR / "undervolt_payloads" / "vfe_plus35.bin").read_bytes()
            self.assertEqual(got, exp)
            # wrong --vbios fails closed
            bad = dict(gpu, vbios_version="88.00.8D.00.08")
            with self.assertRaises(mod.UndervoltError) as cm:
                mod.build_payloads_from_dumps([bad], {0: dump}, {0: 35}, root)
            self.assertIn("does not match --vbios", str(cm.exception))

    def test_cmd_persist(self):
        mod = self.mod
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pay = root / "gpu0.bin"
            pay.write_bytes(b"x")
            conf = root / "undervolt.conf"
            conf.write_text("GPU0_BDF=0000:02:00.0\nGPU0_PAYLOAD=%s\n" % pay.as_posix())
            old_conf, old_root, old_run = mod.CONF, mod.need_root, mod.run
            try:
                mod.CONF = conf
                mod.need_root = lambda: None
                calls = []

                def fake_run(cmd, timeout=20, check=False):
                    calls.append(cmd)
                    if cmd[:2] == ["systemctl", "is-enabled"]:
                        return _ns(0, "enabled\n", "")
                    return _ns(0, "", "")

                mod.run = fake_run
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = mod.cmd_persist(types.SimpleNamespace())
                self.assertEqual(rc, 0)
                self.assertIn("persist OK", buf.getvalue())
                enables = [c[2] for c in calls if c[:2] == ["systemctl", "enable"]]
                self.assertEqual(enables, mod.PERSIST_UNITS)
                # idempotent: already enabled returns 0
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(mod.cmd_persist(types.SimpleNamespace()), 0)
                # one unit not enabled -> rc 2
                def fake_run_disabled(cmd, timeout=20, check=False):
                    if cmd[:2] == ["systemctl", "is-enabled"] and cmd[2] == "v100-deadman.timer":
                        return _ns(1, "disabled\n", "")
                    return fake_run(cmd, timeout=timeout, check=check)

                mod.run = fake_run_disabled
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = mod.cmd_persist(types.SimpleNamespace())
                self.assertEqual(rc, 2)
                self.assertIn("persist FAILED", buf.getvalue())
                self.assertIn("v100-deadman.timer", buf.getvalue())
                # missing configured payload fails closed
                conf.write_text("GPU0_BDF=0000:02:00.0\nGPU0_PAYLOAD=%s\n" % (root / "gone.bin").as_posix())
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = mod.cmd_persist(types.SimpleNamespace())
                self.assertEqual(rc, 2)
                self.assertIn("payload missing", buf.getvalue())
            finally:
                mod.CONF, mod.need_root, mod.run = old_conf, old_root, old_run

    # ---- round 3: calibrate decision logic (pure, mocked outcomes) ----

    @staticmethod
    def _ok_gpu(power=100.0, temp=60.0):
        return {"ok": True, "faults": [], "max_temp": temp, "max_power": power}

    @staticmethod
    def _fail_gpu(msg="verify MISMATCH mem_hash", power=100.0, temp=60.0):
        return {"ok": False, "faults": [msg], "max_temp": temp, "max_power": power}

    def _probe_result(self, gpus, latched=False, global_fault=None):
        ok = not latched and not global_fault and all(r["ok"] for r in gpus.values())
        return {"ok": ok, "latched": latched, "global_fault": global_fault, "gpus": gpus}

    def test_calibration_candidates(self):
        mod = self.mod
        self.assertEqual(mod.calibration_candidates(100, 300, 50), [100, 150, 200, 250, 300])
        self.assertEqual(mod.calibration_candidates(100, 300, 75), [100, 175, 250])
        self.assertEqual(mod.calibration_candidates(100, 100, 50), [100])
        self.assertEqual(mod.calibration_candidates(100, 99, 50), [])
        self.assertEqual(mod.calibration_candidates(100, 300, 0), [])

    def test_calibrate_all_pass_reaches_max(self):
        mod = self.mod
        apply_calls = []
        probe_calls = []
        logs = []
        powers = [100.0, 95.0, 90.0, 85.0, 80.0]
        seq = iter(powers)

        def apply_fn(offsets):
            apply_calls.append(dict(offsets))
            return True

        def probe_fn(offsets, seconds, is_soak):
            probe_calls.append((dict(offsets), seconds, is_soak))
            p = next(seq)
            return self._probe_result({i: self._ok_gpu(p) for i in offsets})

        res = mod.run_calibration([0, 1], 100, 300, 50, 8.0, 0.0,
                                  apply_fn=apply_fn, probe_fn=probe_fn, log_fn=logs.append)
        self.assertTrue(res["ok"])
        self.assertFalse(res["aborted"])
        self.assertEqual(res["chosen"], {0: 250, 1: 250})
        self.assertEqual(len(res["steps"]), 5)
        self.assertEqual([c["offsets"] for c in res["steps"]],
                         [{0: 100, 1: 100}, {0: 150, 1: 150}, {0: 200, 1: 200},
                          {0: 250, 1: 250}, {0: 300, 1: 300}])
        # 5 candidate applies + 1 final apply of chosen offsets
        self.assertEqual(len(apply_calls), 6)
        self.assertEqual(apply_calls[-1], {0: 250, 1: 250})
        self.assertFalse(any(c[2] for c in probe_calls))
        self.assertTrue(any("probe step 1 start" in x for x in logs))
        self.assertTrue(any("calibrate OK" in x for x in logs))
        self.assertTrue(all(s["status"] == "reached_max" for s in res["states"].values()))

    def test_calibrate_plateau_stops_early(self):
        mod = self.mod
        apply_calls = []
        probe_calls = []
        logs = []
        # gains: 100->97 = 3.0W (>= 2.5 continue), 97->96 = 1.0W (< 2.5 plateau)
        powers = iter([100.0, 97.0, 96.0])

        def apply_fn(offsets):
            apply_calls.append(dict(offsets))
            return True

        def probe_fn(offsets, seconds, is_soak):
            probe_calls.append(dict(offsets))
            p = next(powers)
            return self._probe_result({i: self._ok_gpu(p) for i in offsets})

        res = mod.run_calibration([0, 1], 100, 300, 50, 8.0, 0.0,
                                  apply_fn=apply_fn, probe_fn=probe_fn, log_fn=logs.append)
        self.assertTrue(res["ok"])
        self.assertEqual(res["chosen"], {0: 150, 1: 150})
        self.assertEqual(len(res["steps"]), 3)
        self.assertEqual(len(probe_calls), 3)
        self.assertEqual(len(apply_calls), 4)
        self.assertTrue(all(s["status"] == "plateau" for s in res["states"].values()))
        self.assertTrue(any("plateau" in x.lower() for x in logs))

    def test_calibrate_fault_backs_off_per_gpu(self):
        mod = self.mod
        apply_calls = []
        logs = []
        outcomes = [
            {0: self._ok_gpu(100.0), 1: self._ok_gpu(100.0)},
            {0: self._ok_gpu(96.0), 1: self._ok_gpu(96.0)},
            {0: self._fail_gpu("verify MISMATCH mem_hash"), 1: self._ok_gpu(92.0)},
            {1: self._ok_gpu(88.0)},
            {1: self._ok_gpu(84.0)},
        ]
        it = iter(outcomes)

        def apply_fn(offsets):
            apply_calls.append(dict(offsets))
            return True

        def probe_fn(offsets, seconds, is_soak):
            return self._probe_result(next(it))

        res = mod.run_calibration([0, 1], 100, 300, 50, 8.0, 0.0, backoff=30,
                                  apply_fn=apply_fn, probe_fn=probe_fn, log_fn=logs.append)
        self.assertTrue(res["ok"])
        self.assertEqual(res["chosen"], {0: 120, 1: 270})
        self.assertEqual(res["states"][0]["status"], "fault_backoff")
        self.assertEqual(res["states"][0]["last_good"], 150)
        self.assertEqual(res["states"][1]["status"], "reached_max")
        # step 4 applied GPU0 at its backed-off chosen offset, not the failed +200
        self.assertEqual(apply_calls[3], {0: 120, 1: 250})
        self.assertEqual(apply_calls[-1], {0: 120, 1: 270})
        self.assertTrue(any("backed off 30" in x for x in logs))

    def test_calibrate_floor_failure_aborts(self):
        mod = self.mod
        apply_calls = []
        probe_calls = []
        outcomes = [
            {0: self._fail_gpu("verify MISMATCH tc_hash"), 1: self._ok_gpu(100.0)},
        ]
        it = iter(outcomes)

        def apply_fn(offsets):
            apply_calls.append(dict(offsets))
            return True

        def probe_fn(offsets, seconds, is_soak):
            probe_calls.append(dict(offsets))
            return self._probe_result(next(it))

        res = mod.run_calibration([0, 1], 100, 300, 50, 8.0, 60.0,
                                  apply_fn=apply_fn, probe_fn=probe_fn)
        self.assertFalse(res["ok"])
        self.assertTrue(res["aborted"])
        self.assertIn("start offset +100", res["reason"])
        self.assertEqual(res["states"][0]["status"], "failed_floor")
        self.assertIsNone(res["states"][0]["chosen"])
        self.assertEqual(len(apply_calls), 1)
        self.assertEqual(len(probe_calls), 1)
        self.assertIsNone(res["soak"])

    def test_calibrate_latch_and_apply_failure_abort(self):
        mod = self.mod
        apply_calls = []

        def apply_fn(offsets):
            apply_calls.append(dict(offsets))
            return True

        def probe_latched(offsets, seconds, is_soak):
            return self._probe_result({i: self._fail_gpu("guard emergency latch present") for i in offsets},
                                      latched=True)

        res = mod.run_calibration([0], 100, 300, 50, 8.0, 60.0,
                                  apply_fn=apply_fn, probe_fn=probe_latched)
        self.assertFalse(res["ok"])
        self.assertTrue(res["latched"])
        self.assertIn("emergency latch", res["reason"])
        self.assertEqual(len(apply_calls), 1)

        def probe_ok(offsets, seconds, is_soak):
            return self._probe_result({i: self._ok_gpu(100.0) for i in offsets})

        res = mod.run_calibration([0], 100, 300, 50, 8.0, 0.0,
                                  apply_fn=lambda offs: False, probe_fn=probe_ok)
        self.assertFalse(res["ok"])
        self.assertIn("apply failed", res["reason"])
        self.assertEqual(res["probes"], 0)

    def test_calibrate_soak_failure_backs_off_and_retries(self):
        mod = self.mod
        apply_calls = []
        probe_calls = []
        quick = iter([100.0, 95.0, 90.0])
        soak = iter([
            {0: self._fail_gpu("temp 80.0C >= 79.0C"), 1: self._ok_gpu(90.0)},
            {0: self._ok_gpu(90.0), 1: self._ok_gpu(90.0)},
        ])

        def apply_fn(offsets):
            apply_calls.append(dict(offsets))
            return True

        def probe_fn(offsets, seconds, is_soak):
            probe_calls.append((dict(offsets), is_soak))
            if is_soak:
                return self._probe_result(next(soak))
            p = next(quick)
            return self._probe_result({i: self._ok_gpu(p) for i in offsets})

        res = mod.run_calibration([0, 1], 100, 200, 50, 8.0, 60.0, backoff=30,
                                  apply_fn=apply_fn, probe_fn=probe_fn)
        self.assertTrue(res["ok"])
        self.assertEqual(res["chosen"], {0: 140, 1: 170})
        self.assertEqual(res["states"][0]["status"], "soak_backoff")
        self.assertEqual(res["states"][1]["chosen"], 170)
        # quick candidate applies (3) + final apply + one backoff apply
        self.assertEqual(len(apply_calls), 5)
        self.assertEqual(apply_calls[3], {0: 170, 1: 170})
        self.assertEqual(apply_calls[4], {0: 140, 1: 170})
        self.assertEqual(len(probe_calls), 5)
        self.assertEqual(probe_calls[3], ({0: 170, 1: 170}, True))
        self.assertEqual(probe_calls[4], ({0: 140, 1: 170}, True))

    def test_calibrate_soak_failure_at_floor_aborts(self):
        mod = self.mod
        soak = iter([{0: self._fail_gpu("stress report failure (mem): mem_errors=1")}])

        def apply_fn(offsets):
            return True

        def probe_fn(offsets, seconds, is_soak):
            if is_soak:
                return self._probe_result(next(soak))
            return self._probe_result({0: self._ok_gpu(100.0)})

        res = mod.run_calibration([0], 100, 100, 50, 8.0, 60.0,
                                  apply_fn=apply_fn, probe_fn=probe_fn)
        self.assertFalse(res["ok"])
        self.assertTrue(res["aborted"])
        self.assertIn("soak failed after backoff", res["reason"])
        self.assertEqual(res["states"][0]["chosen"], 100)

    def test_calibrate_thermal_and_power_plateaus(self):
        mod = self.mod
        def run_one(gpu_res, **kw):
            return mod.run_calibration(
                [0], 100, 300, 50, 8.0, 0.0,
                apply_fn=lambda offs: True,
                probe_fn=lambda offs, sec, soak: self._probe_result({0: gpu_res}),
                **kw)
        res = run_one(self._ok_gpu(power=180.0, temp=72.0), temp_limit=70.0)
        self.assertTrue(res["ok"])
        self.assertEqual(res["chosen"], {0: 100})
        self.assertEqual(res["states"][0]["status"], "plateau_thermal")
        self.assertEqual(len(res["steps"]), 1)
        res = run_one(self._ok_gpu(power=195.0, temp=60.0), power_limit=194.0)
        self.assertTrue(res["ok"])
        self.assertEqual(res["chosen"], {0: 100})
        self.assertEqual(res["states"][0]["status"], "plateau_power")
        self.assertEqual(len(res["steps"]), 1)

    def test_calibrate_interrupt_and_rollback_targets(self):
        mod = self.mod
        probes = [self._probe_result({0: self._ok_gpu(100.0), 1: self._ok_gpu(100.0)})]
        calls = {"n": 0}

        def probe_fn(offsets, seconds, is_soak):
            calls["n"] += 1
            if calls["n"] == 1:
                return probes[0]
            raise KeyboardInterrupt()

        res = mod.run_calibration([0, 1], 100, 300, 50, 8.0, 0.0,
                                  apply_fn=lambda offs: True, probe_fn=probe_fn)
        self.assertFalse(res["ok"])
        self.assertTrue(res["interrupted"])
        self.assertEqual(res["chosen"], {})
        self.assertEqual(mod.rollback_targets(res["states"]), {0: 100, 1: 100})
        # rollback_targets returns None if any GPU never passed a probe
        states = {0: {"last_good": 150, "chosen": 170}, 1: {"last_good": None, "chosen": None}}
        self.assertIsNone(mod.rollback_targets(states))
        states = {0: {"last_good": 100, "chosen": 120}}
        self.assertEqual(mod.rollback_targets(states), {0: 100})

    def test_gpu_model_and_collect_gpus_models(self):
        mod = self.mod
        self.assertEqual(mod.gpu_model("Tesla V100S-PCIE-32GB"), "V100S")
        self.assertEqual(mod.gpu_model("Tesla V100S"), "V100S")
        self.assertEqual(mod.gpu_model("TESLA V100S-PCIE-32GB"), "V100S")
        self.assertEqual(mod.gpu_model("Tesla V100-PCIE-16GB"), "V100")
        self.assertEqual(mod.gpu_model("Tesla V100-SXM2-32GB"), "V100")
        self.assertIsNone(mod.gpu_model("Tesla T4"))
        self.assertIsNone(mod.gpu_model(""))
        old_run = mod.run
        try:
            lines = "\n".join([
                "0,00000000:02:00.0,88.00.8D.00.08,Tesla V100-PCIE-16GB,GPU-aaa,200,50,40,45,1380,877,Enabled",
                "1,00000000:03:00.0,88.00.98.00.01,Tesla V100S-PCIE-32GB,GPU-bbb,250,55,41,46,1597,1107,Enabled",
            ])
            mod.run = lambda cmd, timeout=20, check=False: _ns(0, lines, "")
            gpus = mod.collect_gpus()
        finally:
            mod.run = old_run
        self.assertEqual([g["model"] for g in gpus], ["V100", "V100S"])
        self.assertEqual([g["pci.bus_id"] for g in gpus], ["0000:02:00.0", "0000:03:00.0"])
        self.assertEqual(gpus[1]["vbios_version"], "88.00.98.00.01")

    def test_plan_payloads_accepts_v100s_and_mixed(self):
        mod = self.mod
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pay = root / "user_payload.bin"
            pay.write_bytes(b"USERPAYLOAD")
            gpus = [
                {"index": "0", "name": "Tesla V100-PCIE-16GB", "vbios_version": "88.00.8D.00.08",
                 "pci.bus_id": "00000000:02:00.0"},
                {"index": "1", "name": "Tesla V100S-PCIE-32GB", "vbios_version": "88.00.98.00.01",
                 "pci.bus_id": "00000000:03:00.0"},
                {"index": "2", "name": "Tesla V100S-PCIE-32GB", "vbios_version": "88.00.98.00.01",
                 "pci.bus_id": "00000000:04:00.0"},
            ]
            plan = mod.plan_payloads(gpus, {}, root, 100, 100,
                                     gpu0_payload=str(pay), gpu1_payload=str(pay),
                                     gpu2_payload=str(pay))
            self.assertEqual([p["model"] for p in plan], ["V100", "V100S", "V100S"])
            self.assertEqual([p["offset"] for p in plan], [100, 100, 100])
            self.assertEqual([p["dest_name"] for p in plan],
                             ["gpu0_user_payload.bin", "gpu1_user_payload.bin", "gpu2_user_payload.bin"])
            # non-V100/V100S still rejected with a clear message
            bad = [{"index": "0", "name": "Tesla T4", "vbios_version": "90.00.00.00.00",
                    "pci.bus_id": "00000000:02:00.0"}]
            with self.assertRaises(mod.UndervoltError) as cm:
                mod.plan_payloads(bad, {}, root, 100, 100, gpu0_payload=str(pay))
            self.assertIn("not a Tesla V100 or V100S", str(cm.exception))

    def test_model_defaults_and_notes(self):
        mod = self.mod
        template = mod.parse_conf_template("""
GPU0_BDF=0000:02:00.0
GPU1_BDF=0000:03:00.0
POWER_CAP_W=200
SM_CLOCK_LOCK=1380,1380
GPU_NAME_MATCH=V100
""")
        # all V100: unchanged defaults plus model metadata
        v100 = mod.apply_model_defaults(template, {0: "V100", 1: "V100"})
        self.assertEqual(v100["POWER_CAP_W"], "200")
        self.assertEqual(v100["SM_CLOCK_LOCK"], "1380,1380")
        self.assertEqual(v100["GPU0_MODEL"], "V100")
        self.assertEqual(v100["GPU_MODELS"], "V100")
        self.assertEqual(mod.autoconfig_model_notes({0: "V100", 1: "V100"}), [])
        # all V100S: 250 W cap and SM clock lock disabled/auto
        v100s = mod.apply_model_defaults(template, {0: "V100S", 1: "V100S"})
        self.assertEqual(v100s["POWER_CAP_W"], "250")
        self.assertEqual(v100s["SM_CLOCK_LOCK"], "auto")
        self.assertEqual(v100s["GPU0_MODEL"], "V100S")
        self.assertEqual(v100s["GPU_MODELS"], "V100S")
        notes = mod.autoconfig_model_notes({0: "V100S", 1: "V100S"})
        self.assertEqual(len(notes), 1)
        for token in ("Tesla V100S", "UNTESTED", "POWER_CAP_W=250", "SM_CLOCK_LOCK=auto", "HBM"):
            self.assertIn(token, notes[0])
        # mixed: conservative 200 W cap (V100 unchanged) and no SM lock
        mixed = mod.apply_model_defaults(template, {0: "V100", 1: "V100S"})
        self.assertEqual(mixed["POWER_CAP_W"], "200")
        self.assertEqual(mixed["SM_CLOCK_LOCK"], "auto")
        self.assertEqual(mixed["GPU0_MODEL"], "V100")
        self.assertEqual(mixed["GPU1_MODEL"], "V100S")
        self.assertEqual(mixed["GPU_MODELS"], "V100,V100S")
        notes = mod.autoconfig_model_notes({0: "V100", 1: "V100S"})
        self.assertEqual(len(notes), 1)
        for token in ("mixed", "POWER_CAP_W=200", "SM_CLOCK_LOCK=auto", "UNTESTED", "HBM"):
            self.assertIn(token, notes[0])
        # calibrate helper preserves user-edited power settings and adds model keys
        custom = dict(template)
        custom["POWER_CAP_W"] = "230"
        out = mod.ensure_model_keys(custom, [
            {"index": "0", "name": "Tesla V100S-PCIE-32GB"},
            {"index": "1", "name": "Tesla V100-PCIE-16GB"},
        ])
        self.assertEqual(out["POWER_CAP_W"], "230")
        self.assertEqual(out["GPU0_MODEL"], "V100S")
        self.assertEqual(out["GPU1_MODEL"], "V100")
        self.assertEqual(out["GPU_MODELS"], "V100,V100S")
        # render_conf orders model keys and strips stale slots
        lines = dict(v100s)
        lines["GPU2_MODEL"] = "V100S"
        text = mod.render_conf(lines, 2, "2026-01-01T00:00:00Z")
        parsed = mod.parse_conf_template(text)
        self.assertEqual(parsed["GPU0_MODEL"], "V100S")
        self.assertEqual(parsed["GPU_MODELS"], "V100S")
        self.assertNotIn("GPU2_MODEL", parsed)
        keys = [ln.split("=", 1)[0] for ln in text.splitlines() if "=" in ln]
        self.assertLess(keys.index("GPU0_BDF"), keys.index("GPU0_MODEL"))
        self.assertLess(keys.index("GPU0_MODEL"), keys.index("GPU1_BDF"))
        self.assertLess(keys.index("GPU_COUNT"), keys.index("GPU_MODELS"))

    def test_calibrate_cli_dry_run_and_validation(self):
        # dry-run works unprivileged, makes no changes and prints the planned steps
        r = subprocess.run([sys.executable, str(SCRIPT), "calibrate", "--dry-run"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("calibrate dry-run: plan only, no changes will be made", r.stdout)
        self.assertIn("start=+100 max=+250 step=+50 probe=15.0s soak=300.0s backoff=50", r.stdout)
        self.assertIn("+100, +150, +200, +250", r.stdout)
        self.assertIn("dry-run complete; nothing changed", r.stdout)
        r = subprocess.run([sys.executable, str(SCRIPT), "calibrate", "--dry-run",
                            "--max-offset", "450", "--step", "75"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("+100, +175, +250, +325, +400", r.stdout)
        # validation errors return 2 before root/GPU checks
        for argv in (["--start-offset", "0"], ["--max-offset", "501"],
                     ["--start-offset", "200", "--max-offset", "150"],
                     ["--step", "0"], ["--probe-seconds", "0"], ["--soak-seconds", "-1"],
                     ["--backoff", "-1"], ["--plateau-w", "-1"]):
            r = subprocess.run([sys.executable, str(SCRIPT), "calibrate", "--dry-run"] + argv,
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 2, "%s should fail validation" % argv)
            self.assertIn("calibrate: error:", r.stderr)


    # ---- recovery flows (emergency-clear / uninstall / lock refusals) ----

    def test_lock_refusals_apply_verify_stress_persist(self):
        mod = self.mod
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pay = root / "gpu0.bin"
            pay.write_bytes(b"x")
            conf = root / "undervolt.conf"
            conf.write_text("GPU0_BDF=0000:02:00.0\nGPU0_PAYLOAD=%s\nPOWER_CAP_W=200\n" % pay.as_posix())
            lock = root / "emergency.lock"
            lock.write_text("latched\n")
            old = (mod.CONF, mod.EMERG_LOCK, mod.need_root, mod.run, mod.collect_gpus, mod.ensure_stress_bin)
            calls = []

            def fake_run(cmd, timeout=20, check=False):
                calls.append(cmd)
                return _ns(127, "", "should not be called")

            try:
                mod.CONF = conf
                mod.EMERG_LOCK = lock
                mod.need_root = lambda: None
                mod.run = fake_run
                mod.collect_gpus = lambda: []
                mod.ensure_stress_bin = lambda: None
                # apply refuses even with --force; latch is not removed
                for force in (False, True):
                    with self.assertRaises(SystemExit) as cm:
                        mod.cmd_apply(types.SimpleNamespace(force=force))
                    msg = str(cm.exception)
                    self.assertIn("emergency lock present", msg)
                    self.assertIn("emergency-clear", msg)
                    self.assertIn("--force does NOT override", msg)
                    self.assertTrue(lock.exists())
                # verify refuses
                with self.assertRaises(SystemExit) as cm:
                    mod.cmd_verify(types.SimpleNamespace(save_stock=False))
                msg = str(cm.exception)
                self.assertIn("emergency lock present", msg)
                self.assertIn("emergency-clear", msg)
                self.assertIn("uninstall --yes", msg)
                # stress refuses
                with self.assertRaises(SystemExit) as cm:
                    mod.cmd_stress(types.SimpleNamespace(seconds=10, hard=False, mem_mb=0, allow_busy=False))
                msg = str(cm.exception)
                self.assertIn("emergency lock present", msg)
                self.assertIn("emergency-clear", msg)
                # persist refuses
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = mod.cmd_persist(types.SimpleNamespace())
                self.assertEqual(rc, 2)
                self.assertIn("refusing to enable boot units while latched", buf.getvalue())
                self.assertTrue(lock.exists())
                self.assertEqual(calls, [])
            finally:
                (mod.CONF, mod.EMERG_LOCK, mod.need_root, mod.run,
                 mod.collect_gpus, mod.ensure_stress_bin) = old

    def test_status_lock_recovery_hints(self):
        mod = self.mod
        with tempfile.TemporaryDirectory() as td:
            lock = Path(td) / "emergency.lock"
            lock.write_text("fault\n")
            old = (mod.CONF, mod.EMERG_LOCK, mod.HEARTBEAT, mod.STOCK_HASHES,
                   mod.systemd_active, mod.collect_gpus)
            try:
                mod.CONF = Path(td) / "missing.conf"
                mod.EMERG_LOCK = lock
                mod.HEARTBEAT = Path(td) / "missing-heartbeat.json"
                mod.STOCK_HASHES = Path(td) / "missing-hashes.json"
                mod.systemd_active = lambda u: False
                mod.collect_gpus = lambda: []
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = mod.cmd_status(types.SimpleNamespace())
                out = buf.getvalue()
                self.assertIsNone(rc)
                self.assertIn("emergency.lock: PRESENT", out)
                self.assertIn("/var/log/v100-emergency-latest.log", out)
                self.assertIn("/var/log/v100-guard.log", out)
                self.assertIn("nvidia-smi -q -d ECC,PAGE_RETIREMENT", out)
                self.assertIn("sudo bee-undervolt emergency-clear", out)
                self.assertIn("uninstall --yes && sudo reboot", out)
                self.assertIn("systemctl disable --now v100-deadman.timer", out)
            finally:
                (mod.CONF, mod.EMERG_LOCK, mod.HEARTBEAT, mod.STOCK_HASHES,
                 mod.systemd_active, mod.collect_gpus) = old

    def _emergency_clear_fakes(self, mod, lock, restart_rc=0, recreate_lock=False):
        calls = []

        def fake_run(cmd, timeout=20, check=False):
            calls.append(cmd)
            if cmd[:2] == ["systemctl", "restart"] and cmd[2] == "v100-dual-protection.service":
                if recreate_lock:
                    lock.write_text("recreated\n")
                return _ns(restart_rc, "", "" if restart_rc == 0 else "restart failed")
            if cmd[:2] == ["systemctl", "is-active"]:
                return _ns(0, "active\n", "")
            if cmd[:2] in (["systemctl", "stop"], ["systemctl", "start"]):
                return _ns(0, "", "")
            if cmd and cmd[0] == mod.SMI:
                return _ns(0, "", "")
            return _ns(0, "", "")

        return calls, fake_run

    def test_emergency_clear_success_order_and_messages(self):
        mod = self.mod
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock = root / "emergency.lock"
            lock.write_text("fault\n")
            conf = root / "undervolt.conf"
            conf.write_text("POWER_CAP_W=200\n")
            gpu = {"index": "0", "uuid": "GPU-aaa", "pci.bus_id": "0000:02:00.0", "name": "Tesla V100"}
            calls, fake_run = self._emergency_clear_fakes(mod, lock)
            old = (mod.CONF, mod.EMERG_LOCK, mod.need_root, mod.collect_gpus, mod.run, mod.time.sleep)
            try:
                mod.CONF = conf
                mod.EMERG_LOCK = lock
                mod.need_root = lambda: None
                mod.collect_gpus = lambda: [gpu]
                mod.run = fake_run
                mod.time.sleep = lambda s: None
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = mod.cmd_emergency_clear(types.SimpleNamespace())
                out = buf.getvalue()
                self.assertEqual(rc, 0)
                self.assertFalse(lock.exists())
                self.assertIn("removed emergency lock", out)
                self.assertIn("restored power cap 200 W on GPU0", out)
                self.assertIn("guard baseline refreshed", out)
                self.assertIn("Next: inspect /var/log/v100-emergency-latest.log", out)
                self.assertIn("sudo bee-undervolt verify", out)
                self.assertIn("sudo bee-undervolt uninstall --yes && sudo reboot", out)
                self.assertIn([mod.SMI, "-i", "GPU-aaa", "--power-limit=200"], calls)
                idx_stop_timer = calls.index(["systemctl", "stop", "v100-deadman.timer"])
                idx_stop_health = calls.index(["systemctl", "stop", "v100-dual-health.service"])
                idx_restart_prot = calls.index(["systemctl", "restart", "v100-dual-protection.service"])
                idx_start_health = calls.index(["systemctl", "start", "v100-dual-health.service"])
                idx_start_timer = calls.index(["systemctl", "start", "v100-deadman.timer"])
                self.assertLess(idx_stop_timer, idx_stop_health)
                self.assertLess(idx_stop_health, idx_restart_prot)
                self.assertLess(idx_restart_prot, idx_start_health)
                self.assertLess(idx_start_health, idx_start_timer)
                for u in ("v100-dual-protection.service", "v100-dual-health.service", "v100-deadman.timer"):
                    self.assertIn(["systemctl", "is-active", "--quiet", u], calls)
            finally:
                (mod.CONF, mod.EMERG_LOCK, mod.need_root, mod.collect_gpus, mod.run,
                 mod.time.sleep) = old

    def test_emergency_clear_failure_and_recreated_lock(self):
        mod = self.mod
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            conf = root / "undervolt.conf"
            conf.write_text("POWER_CAP_W=200\n")
            gpu = {"index": "0", "uuid": "GPU-aaa", "pci.bus_id": "0000:02:00.0", "name": "Tesla V100"}
            old = (mod.CONF, mod.EMERG_LOCK, mod.need_root, mod.collect_gpus, mod.run, mod.time.sleep)
            try:
                mod.CONF = conf
                mod.need_root = lambda: None
                mod.collect_gpus = lambda: [gpu]
                mod.time.sleep = lambda s: None
                # protection restart failure -> rc 2 with inspect/revert hints
                lock = root / "lock1"
                lock.write_text("fault\n")
                mod.EMERG_LOCK = lock
                _, fake_run = self._emergency_clear_fakes(mod, lock, restart_rc=1)
                mod.run = fake_run
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = mod.cmd_emergency_clear(types.SimpleNamespace())
                out = buf.getvalue()
                self.assertEqual(rc, 2)
                self.assertIn("emergency-clear FAILED", out)
                self.assertIn("restart v100-dual-protection.service failed", out)
                self.assertIn("v100-emergency-latest.log", out)
                self.assertIn("uninstall --yes && sudo reboot", out)
                # lock recreated during protection reconfigure is removed explicitly
                lock2 = root / "lock2"
                lock2.write_text("fault\n")
                mod.EMERG_LOCK = lock2
                _, fake_run2 = self._emergency_clear_fakes(mod, lock2, recreate_lock=True)
                mod.run = fake_run2
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = mod.cmd_emergency_clear(types.SimpleNamespace())
                self.assertEqual(rc, 0)
                self.assertFalse(lock2.exists())
                self.assertIn("removed emergency lock recreated during protection reconfigure", buf.getvalue())
            finally:
                (mod.CONF, mod.EMERG_LOCK, mod.need_root, mod.collect_gpus, mod.run,
                 mod.time.sleep) = old

    def test_uninstall_confirmation_success_and_failures(self):
        mod = self.mod
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            modprobe = root / "zz-v100-vfe-undervolt.conf"
            modprobe.write_text("install nvidia-drm /bin/true\n")
            old = (mod.MODPROBE_BLOCK, mod.need_root, mod.run)
            try:
                mod.MODPROBE_BLOCK = modprobe
                mod.need_root = lambda: None
                calls = []

                def fake_run_ok(cmd, timeout=20, check=False):
                    calls.append(cmd)
                    if cmd[:2] == ["systemctl", "is-active"]:
                        return _ns(3, "inactive\n", "")
                    if cmd[:2] == ["systemctl", "is-enabled"]:
                        return _ns(1, "disabled\n", "")
                    if cmd[:2] == ["systemctl", "disable"]:
                        return _ns(0, "", "")
                    return _ns(0, "", "")

                mod.run = fake_run_ok
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = mod.cmd_uninstall(types.SimpleNamespace(yes=False))
                self.assertEqual(rc, 1)
                self.assertTrue(modprobe.exists())
                self.assertIn("sudo bee-undervolt uninstall --yes", buf.getvalue())
                self.assertIn("Manual equivalent", buf.getvalue())
                self.assertEqual(calls, [])
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = mod.cmd_uninstall(types.SimpleNamespace(yes=True))
                out = buf.getvalue()
                self.assertEqual(rc, 0)
                self.assertFalse(modprobe.exists())
                self.assertIn("uninstalled: disabled/stopped 5 units", out)
                self.assertIn("/etc/v100 (config, payloads, logs) was NOT deleted.", out)
                self.assertIn("Reboot now to restore stock", out)
                disabled = [c[3] for c in calls if c[:2] == ["systemctl", "disable"]]
                self.assertEqual(disabled, list(mod.UNINSTALL_UNITS))
                self.assertEqual(len(mod.UNINSTALL_UNITS), 5)
                # unit still enabled after disable -> rc 2 with manual fallback hint
                modprobe.write_text("x\n")

                def fake_run_still_enabled(cmd, timeout=20, check=False):
                    if cmd[:2] == ["systemctl", "is-active"]:
                        return _ns(3, "inactive\n", "")
                    if cmd[:2] == ["systemctl", "is-enabled"]:
                        if cmd[2] == "v100-dual-health.service":
                            return _ns(0, "enabled\n", "")
                        return _ns(1, "disabled\n", "")
                    return _ns(0, "", "")

                mod.run = fake_run_still_enabled
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = mod.cmd_uninstall(types.SimpleNamespace(yes=True))
                out = buf.getvalue()
                self.assertEqual(rc, 2)
                self.assertIn("uninstall completed with errors", out)
                self.assertIn("v100-dual-health.service", out)
                self.assertIn("still enabled", out)
                self.assertIn("Manual fallback: sudo systemctl disable --now", out)
                # still-active unit also fails
                modprobe.write_text("x\n")

                def fake_run_still_active(cmd, timeout=20, check=False):
                    if cmd[:2] == ["systemctl", "is-active"]:
                        if cmd[3] == "v100-deadman.timer":
                            return _ns(0, "active\n", "")
                        return _ns(3, "inactive\n", "")
                    if cmd[:2] == ["systemctl", "is-enabled"]:
                        return _ns(1, "disabled\n", "")
                    return _ns(0, "", "")

                mod.run = fake_run_still_active
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = mod.cmd_uninstall(types.SimpleNamespace(yes=True))
                self.assertEqual(rc, 2)
                self.assertIn("v100-deadman.timer (active", buf.getvalue())
                # modprobe removal failure -> rc 2
                if modprobe.exists():
                    modprobe.unlink()
                modprobe.mkdir()
                mod.run = fake_run_ok
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = mod.cmd_uninstall(types.SimpleNamespace(yes=True))
                self.assertEqual(rc, 2)
                self.assertIn("remove", buf.getvalue())
                modprobe.rmdir()
            finally:
                mod.MODPROBE_BLOCK, mod.need_root, mod.run = old


    # ---- fan mode CLI / config helpers ----

    def test_fan_effective_and_plan_pure(self):
        mod = self.mod
        self.assertEqual(mod.fan_pwm_percent(217), 85)
        self.assertEqual(mod.fan_pwm_percent(255), 100)
        self.assertEqual(mod.fan_pwm_percent(128), 50)
        self.assertEqual(mod.fan_pwm_percent(0), 0)
        self.assertEqual(mod.fan_effective({}), ("quiet", 217, []))
        self.assertEqual(mod.fan_effective({"FAN_MODE": "quiet", "FAN_PWM": "255"}), ("quiet", 217, []))
        self.assertEqual(mod.fan_effective({"FAN_MODE": "max", "FAN_PWM": "10"}), ("max", 255, []))
        self.assertEqual(mod.fan_effective({"FAN_MODE": "custom", "FAN_PWM": "128"}), ("custom", 128, []))
        mode, pwm, notes = mod.fan_effective({"FAN_MODE": "custom", "FAN_PWM": "300"})
        self.assertEqual((mode, pwm), ("custom", 217))
        self.assertTrue(any("invalid custom FAN_PWM" in n for n in notes))
        mode, pwm, notes = mod.fan_effective({"FAN_MODE": "loud"})
        self.assertEqual((mode, pwm), ("quiet", 217))
        self.assertTrue(any("invalid FAN_MODE" in n for n in notes))

        p = mod.plan_fan_change("quiet", None, {})
        self.assertEqual(p["updates"], {"FAN_MODE": "quiet"})
        self.assertEqual((p["effective_pwm"], p["percent"]), (217, 85))
        self.assertEqual(p["notes"], [])
        # quiet/max ignore a valid --pwm with a note, but out-of-range still rejected
        p = mod.plan_fan_change("quiet", 100, {})
        self.assertEqual(p["updates"], {"FAN_MODE": "quiet"})
        self.assertEqual(p["effective_pwm"], 217)
        self.assertTrue(any("ignoring --pwm 100" in n for n in p["notes"]))
        p = mod.plan_fan_change("max", 0, {})
        self.assertEqual(p["updates"], {"FAN_MODE": "max"})
        self.assertEqual((p["effective_pwm"], p["percent"]), (255, 100))
        self.assertTrue(any("ignoring --pwm 0" in n for n in p["notes"]))
        for bad in (300, -1, "abc", True):
            with self.assertRaises(mod.UndervoltError):
                mod.plan_fan_change("quiet", bad, {})
        with self.assertRaises(mod.UndervoltError):
            mod.plan_fan_change("quiet", 256, {})
        with self.assertRaises(mod.UndervoltError):
            mod.plan_fan_change("bogus", None, {})
        # custom uses --pwm and stores it in FAN_PWM
        p = mod.plan_fan_change("custom", 128, {})
        self.assertEqual(p["updates"], {"FAN_MODE": "custom", "FAN_PWM": "128"})
        self.assertEqual((p["effective_pwm"], p["percent"]), (128, 50))
        self.assertEqual(p["notes"], [])
        p = mod.plan_fan_change("custom", 0, {})
        self.assertEqual(p["updates"], {"FAN_MODE": "custom", "FAN_PWM": "0"})
        self.assertTrue(any("may stop fans" in n for n in p["notes"]))
        p = mod.plan_fan_change("custom", 100, {})
        self.assertTrue(any("low for passively cooled" in n for n in p["notes"]))
        # custom without --pwm uses valid existing FAN_PWM; missing/invalid fails
        p = mod.plan_fan_change("custom", None, {"FAN_PWM": "200"})
        self.assertEqual(p["updates"], {"FAN_MODE": "custom"})
        self.assertEqual(p["effective_pwm"], 200)
        self.assertTrue(any("using existing FAN_PWM=200" in n for n in p["notes"]))
        for cfg in ({}, {"FAN_PWM": ""}, {"FAN_PWM": "300"}, {"FAN_PWM": "abc"}):
            with self.assertRaises(mod.UndervoltError):
                mod.plan_fan_change("custom", None, cfg)

    def test_fan_update_conf_text_preserves_keys_and_comments(self):
        mod = self.mod
        text = ("# keep this comment\n"
                "GPU0_BDF=0000:02:00.0\n"
                "FAN_MODE=quiet\n"
                "POWER_CAP_W=200\n"
                "FAN_MODE=quiet\n"
                "CUSTOM_KEY=abc\n")
        out = mod.update_conf_text(text, {"FAN_MODE": "custom", "FAN_PWM": "128"})
        self.assertIn("# keep this comment", out)
        self.assertIn("GPU0_BDF=0000:02:00.0", out)
        self.assertIn("POWER_CAP_W=200", out)
        self.assertIn("CUSTOM_KEY=abc", out)
        self.assertIn("FAN_MODE=custom", out)
        self.assertIn("FAN_PWM=128", out)
        self.assertEqual(out.count("FAN_MODE="), 1)
        self.assertTrue(out.endswith("\n"))
        parsed = mod.parse_conf_template(out)
        self.assertEqual(parsed["FAN_MODE"], "custom")
        self.assertEqual(parsed["FAN_PWM"], "128")
        self.assertEqual(parsed["CUSTOM_KEY"], "abc")

    def test_fan_parser_and_help(self):
        mod = self.mod
        ap = mod.build_parser()
        a = ap.parse_args(["fan"])
        self.assertIs(a.func, mod.cmd_fan)
        self.assertIsNone(a.mode)
        self.assertIsNone(a.pwm)
        self.assertFalse(a.dry_run)
        a = ap.parse_args(["fan", "custom", "--pwm", "128", "--dry-run"])
        self.assertEqual((a.mode, a.pwm, a.dry_run), ("custom", 128, True))
        a = ap.parse_args(["fan", "max"])
        self.assertEqual(a.mode, "max")
        with self.assertRaises(SystemExit):
            ap.parse_args(["fan", "loud"])
        r = subprocess.run([sys.executable, str(SCRIPT), "fan", "--help"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        for token in ("quiet", "max", "custom", "85%", "100%", "217", "255",
                      "--pwm", "--dry-run", "fan custom --pwm 128", "fan max"):
            self.assertIn(token, r.stdout)

    def test_fan_inspect(self):
        mod = self.mod
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            conf = root / "undervolt.conf"
            conf.write_text("FAN_MODE=custom\nFAN_PWM=128\nFAN_PATH=auto\nFAN_CHANNELS=3\n"
                            "FAN_PWM_CHANNELS=1,2\n")
            old_conf, old_lock = mod.CONF, mod.EMERG_LOCK
            try:
                mod.CONF = conf
                mod.EMERG_LOCK = root / "missing.lock"
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = mod.cmd_fan(types.SimpleNamespace(mode=None, pwm=None, dry_run=False))
                out = buf.getvalue()
                self.assertEqual(rc, 0)
                self.assertIn("== UnderVolta fan ==", out)
                self.assertIn("mode: custom", out)
                self.assertIn("effective PWM: 128/255 (50%)", out)
                self.assertIn("FAN_PATH=auto", out)
                self.assertIn("FAN_PWM_CHANNELS=1,2", out)
                self.assertIn("quiet=217/255 (85%", out)
                self.assertIn("max=255/255 (100%", out)
                self.assertIn("set: sudo bee-undervolt fan quiet | max | custom --pwm N [--dry-run]", out)
                # missing config shows quiet default
                mod.CONF = root / "missing.conf"
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = mod.cmd_fan(types.SimpleNamespace(mode=None, pwm=None, dry_run=False))
                out = buf.getvalue()
                self.assertEqual(rc, 0)
                self.assertIn("config: missing", out)
                self.assertIn("mode: quiet", out)
                self.assertIn("effective PWM: 217/255 (85%)", out)
                # --pwm without mode is rejected
                buf_err = io.StringIO()
                with contextlib.redirect_stderr(buf_err):
                    rc = mod.cmd_fan(types.SimpleNamespace(mode=None, pwm=128, dry_run=False))
                self.assertEqual(rc, 2)
                self.assertIn("--pwm requires a mode", buf_err.getvalue())
            finally:
                mod.CONF, mod.EMERG_LOCK = old_conf, old_lock

    def test_fan_set_dry_run(self):
        mod = self.mod
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            conf = root / "undervolt.conf"
            orig = "FAN_MODE=quiet\nFAN_PWM=200\nPOWER_CAP_W=200\n"
            conf.write_text(orig)
            old = (mod.CONF, mod.EMERG_LOCK, mod.need_root)
            try:
                mod.CONF = conf
                mod.EMERG_LOCK = root / "missing.lock"
                mod.need_root = lambda: (_ for _ in ()).throw(AssertionError("dry-run must not require root"))
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = mod.cmd_fan(types.SimpleNamespace(mode="max", pwm=None, dry_run=True))
                out = buf.getvalue()
                self.assertEqual(rc, 0)
                self.assertIn("fan dry-run: no changes will be made", out)
                self.assertIn("planned: mode=max effective PWM=255/255 (100%)", out)
                self.assertIn("would set FAN_MODE=max", out)
                self.assertIn("dry-run complete; nothing changed", out)
                self.assertEqual(conf.read_text(), orig)
                # quiet with --pwm shows ignored note and keeps FAN_PWM unchanged if applied
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = mod.cmd_fan(types.SimpleNamespace(mode="quiet", pwm=250, dry_run=True))
                self.assertEqual(rc, 0)
                self.assertIn("note: ignoring --pwm 250", buf.getvalue())
                self.assertEqual(conf.read_text(), orig)
            finally:
                mod.CONF, mod.EMERG_LOCK, mod.need_root = old

    def test_fan_set_success_preserves_keys_and_restarts_guard(self):
        mod = self.mod
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            conf = root / "undervolt.conf"
            conf.write_text("# keep this comment\nGPU0_BDF=0000:02:00.0\nPOWER_CAP_W=200\n"
                            "FAN_MODE=quiet\nFAN_PWM=200\nCUSTOM_KEY=abc\n")
            script = root / "v100-fan-max.sh"
            script.write_text("#!/bin/bash\nexit 0\n")
            old = (mod.CONF, mod.EMERG_LOCK, mod.need_root, mod.run)
            old_env = os.environ.get("BEE_FAN_SCRIPT")
            calls = []

            def fake_run(cmd, timeout=20, check=False):
                calls.append(cmd)
                if cmd[0] == "bash":
                    return _ns(0, "applying duty\nPWM 128 verified\n", "")
                if cmd[:2] == ["systemctl", "is-active"]:
                    return _ns(0, "active\n", "")
                if cmd[:2] == ["systemctl", "restart"] and cmd[2] == "v100-dual-health.service":
                    return _ns(0, "", "")
                return _ns(0, "", "")

            try:
                mod.CONF = conf
                mod.EMERG_LOCK = root / "missing.lock"
                mod.need_root = lambda: None
                mod.run = fake_run
                os.environ["BEE_FAN_SCRIPT"] = str(script)
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = mod.cmd_fan(types.SimpleNamespace(mode="custom", pwm=128, dry_run=False))
                out = buf.getvalue()
                self.assertEqual(rc, 0)
                parsed = mod.parse_conf_template(conf.read_text())
                self.assertEqual(parsed["FAN_MODE"], "custom")
                self.assertEqual(parsed["FAN_PWM"], "128")
                self.assertEqual(parsed["GPU0_BDF"], "0000:02:00.0")
                self.assertEqual(parsed["POWER_CAP_W"], "200")
                self.assertEqual(parsed["CUSTOM_KEY"], "abc")
                self.assertIn("# keep this comment", conf.read_text())
                self.assertIn("saved mode=custom effective PWM=128/255 (50%)", out)
                self.assertIn("applied immediately via", out)
                self.assertIn("restarted v100-dual-health.service", out)
                self.assertIn("emergency full-fan behavior is unchanged", out)
                self.assertIn(["bash", str(script)], calls)
                self.assertIn(["systemctl", "restart", "v100-dual-health.service"], calls)
                # quiet ignores --pwm and leaves FAN_PWM untouched for later custom use
                calls.clear()
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = mod.cmd_fan(types.SimpleNamespace(mode="quiet", pwm=255, dry_run=False))
                out = buf.getvalue()
                self.assertEqual(rc, 0)
                parsed = mod.parse_conf_template(conf.read_text())
                self.assertEqual(parsed["FAN_MODE"], "quiet")
                self.assertEqual(parsed["FAN_PWM"], "128")
                self.assertIn("ignoring --pwm 255", out)
                self.assertNotIn("FAN_PWM=255", conf.read_text())
                # max sets mode only, effective 100%
                calls.clear()
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = mod.cmd_fan(types.SimpleNamespace(mode="max", pwm=None, dry_run=False))
                out = buf.getvalue()
                self.assertEqual(rc, 0)
                parsed = mod.parse_conf_template(conf.read_text())
                self.assertEqual(parsed["FAN_MODE"], "max")
                self.assertEqual(parsed["FAN_PWM"], "128")
                self.assertIn("saved mode=max effective PWM=255/255 (100%)", out)
            finally:
                mod.CONF, mod.EMERG_LOCK, mod.need_root, mod.run = old
                if old_env is None:
                    os.environ.pop("BEE_FAN_SCRIPT", None)
                else:
                    os.environ["BEE_FAN_SCRIPT"] = old_env

    def test_fan_set_validation_and_emergency_lock_refusal(self):
        mod = self.mod
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            conf = root / "undervolt.conf"
            orig = "FAN_MODE=quiet\nFAN_PWM=200\n"
            conf.write_text(orig)
            old = (mod.CONF, mod.EMERG_LOCK, mod.need_root, mod.run)
            calls = []
            try:
                mod.CONF = conf
                mod.EMERG_LOCK = root / "missing.lock"
                mod.need_root = lambda: None
                mod.run = lambda cmd, timeout=20, check=False: calls.append(cmd) or _ns(0, "", "")
                for args in (types.SimpleNamespace(mode="bogus", pwm=None, dry_run=False),
                             types.SimpleNamespace(mode="quiet", pwm=300, dry_run=False),
                             types.SimpleNamespace(mode="custom", pwm=-1, dry_run=False),
                             types.SimpleNamespace(mode="custom", pwm=None, dry_run=False)):
                    if args.mode == "custom" and args.pwm is None:
                        conf.write_text("FAN_MODE=quiet\n")
                    buf_err = io.StringIO()
                    with contextlib.redirect_stderr(buf_err):
                        rc = mod.cmd_fan(args)
                    self.assertEqual(rc, 2, args)
                    self.assertIn("fan: error:", buf_err.getvalue())
                conf.write_text(orig)
                # config missing -> rc 2, no changes
                mod.CONF = root / "missing.conf"
                buf_err = io.StringIO()
                with contextlib.redirect_stderr(buf_err):
                    rc = mod.cmd_fan(types.SimpleNamespace(mode="max", pwm=None, dry_run=False))
                self.assertEqual(rc, 2)
                self.assertIn("config missing", buf_err.getvalue())
                # emergency lock -> refuse even max; config unchanged, no fan script run
                mod.CONF = conf
                lock = root / "emergency.lock"
                lock.write_text("fault\n")
                mod.EMERG_LOCK = lock
                buf_err = io.StringIO()
                with contextlib.redirect_stderr(buf_err):
                    rc = mod.cmd_fan(types.SimpleNamespace(mode="max", pwm=None, dry_run=False))
                self.assertEqual(rc, 2)
                self.assertEqual(conf.read_text(), orig)
                self.assertIn("emergency lock present", buf_err.getvalue())
                self.assertIn("full duty", buf_err.getvalue())
                self.assertIn("emergency-clear", buf_err.getvalue())
                self.assertEqual(calls, [])
                # dry-run under lock is allowed and notes the refusal
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = mod.cmd_fan(types.SimpleNamespace(mode="max", pwm=None, dry_run=True))
                self.assertEqual(rc, 0)
                self.assertIn("emergency lock present", buf.getvalue())
            finally:
                mod.CONF, mod.EMERG_LOCK, mod.need_root, mod.run = old

    def test_fan_set_script_missing_failure_and_guard_states(self):
        mod = self.mod
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            conf = root / "undervolt.conf"
            orig = "FAN_MODE=quiet\nFAN_PWM=200\n"
            script = root / "v100-fan-max.sh"
            script.write_text("#!/bin/bash\nexit 0\n")
            old = (mod.CONF, mod.EMERG_LOCK, mod.need_root, mod.run)
            old_env = os.environ.get("BEE_FAN_SCRIPT")
            try:
                mod.CONF = conf
                mod.EMERG_LOCK = root / "missing.lock"
                mod.need_root = lambda: None
                # script failure: config saved, rc 2, manual next step
                conf.write_text(orig)
                mod.run = lambda cmd, timeout=20, check=False: _ns(1, "", "boom")
                os.environ["BEE_FAN_SCRIPT"] = str(script)
                buf = io.StringIO()
                buf_err = io.StringIO()
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf_err):
                    rc = mod.cmd_fan(types.SimpleNamespace(mode="quiet", pwm=None, dry_run=False))
                self.assertEqual(rc, 2)
                self.assertEqual(mod.parse_conf_template(conf.read_text())["FAN_MODE"], "quiet")
                self.assertIn("failed rc=1", buf_err.getvalue())
                self.assertIn("setting is saved", buf_err.getvalue())
                # script missing: config saved, rc 0 with next-step explanation
                conf.write_text(orig)
                os.environ["BEE_FAN_SCRIPT"] = str(root / "no-such-fan-script.sh")
                calls = []
                mod.run = lambda cmd, timeout=20, check=False: calls.append(cmd) or _ns(0, "", "")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = mod.cmd_fan(types.SimpleNamespace(mode="max", pwm=None, dry_run=False))
                out = buf.getvalue()
                self.assertEqual(rc, 0)
                self.assertEqual(calls, [])
                self.assertEqual(mod.parse_conf_template(conf.read_text())["FAN_MODE"], "max")
                self.assertIn("fan helper script not found", out)
                self.assertIn("NOT applied yet", out)
                self.assertIn("/usr/local/libexec/v100-fan-max.sh", out)
                # guard restart failure -> rc 2 with manual restart hint
                conf.write_text(orig)
                os.environ["BEE_FAN_SCRIPT"] = str(script)
                calls = []

                def fake_run_restart_fail(cmd, timeout=20, check=False):
                    calls.append(cmd)
                    if cmd[0] == "bash":
                        return _ns(0, "applied\n", "")
                    if cmd[:2] == ["systemctl", "is-active"]:
                        return _ns(0, "active\n", "")
                    if cmd[:2] == ["systemctl", "restart"]:
                        return _ns(1, "", "restart denied")
                    return _ns(0, "", "")

                mod.run = fake_run_restart_fail
                buf = io.StringIO()
                buf_err = io.StringIO()
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf_err):
                    rc = mod.cmd_fan(types.SimpleNamespace(mode="max", pwm=None, dry_run=False))
                self.assertEqual(rc, 2)
                self.assertEqual(mod.parse_conf_template(conf.read_text())["FAN_MODE"], "max")
                self.assertIn("could not restart v100-dual-health.service", buf_err.getvalue())
                self.assertIn("systemctl restart v100-dual-health.service", buf_err.getvalue())
                # guard inactive -> rc 0, explains next start/boot
                conf.write_text(orig)
                calls.clear()

                def fake_run_inactive(cmd, timeout=20, check=False):
                    calls.append(cmd)
                    if cmd[0] == "bash":
                        return _ns(0, "applied\n", "")
                    if cmd[:2] == ["systemctl", "is-active"]:
                        return _ns(3, "inactive\n", "")
                    return _ns(0, "", "")

                mod.run = fake_run_inactive
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = mod.cmd_fan(types.SimpleNamespace(mode="max", pwm=None, dry_run=False))
                self.assertEqual(rc, 0)
                self.assertIn("v100-dual-health.service is not active", buf.getvalue())
                self.assertFalse(any(c[:2] == ["systemctl", "restart"] for c in calls))
            finally:
                mod.CONF, mod.EMERG_LOCK, mod.need_root, mod.run = old
                if old_env is None:
                    os.environ.pop("BEE_FAN_SCRIPT", None)
                else:
                    os.environ["BEE_FAN_SCRIPT"] = old_env

    def test_status_fan_mode_line_and_render_default(self):
        mod = self.mod
        # render_conf injects FAN_MODE=quiet default and preserves custom value
        lines = mod.parse_conf_template("FAN_MODE=max\nPOWER_CAP_W=200\n")
        out = mod.parse_conf_template(mod.render_conf(lines, 1, "2026-01-01T00:00:00Z"))
        self.assertEqual(out["FAN_MODE"], "max")
        lines = mod.parse_conf_template("POWER_CAP_W=200\n")
        out = mod.parse_conf_template(mod.render_conf(lines, 1, "2026-01-01T00:00:00Z"))
        self.assertEqual(out["FAN_MODE"], "quiet")
        self.assertEqual(out["FAN_PWM"], "217")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            conf = root / "undervolt.conf"
            conf.write_text("FAN_MODE=custom\nFAN_PWM=128\nFAN_PATH=auto\nPOWER_CAP_W=200\n")
            old = (mod.CONF, mod.EMERG_LOCK, mod.HEARTBEAT, mod.STOCK_HASHES,
                   mod.systemd_active, mod.collect_gpus)
            try:
                mod.CONF = conf
                mod.EMERG_LOCK = root / "missing.lock"
                mod.HEARTBEAT = root / "missing-hb.json"
                mod.STOCK_HASHES = root / "missing-hashes.json"
                mod.systemd_active = lambda u: False
                mod.collect_gpus = lambda: []
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    mod.cmd_status(types.SimpleNamespace())
                status = buf.getvalue()
                self.assertIn("fan mode:", status)
                self.assertIn("custom -> effective PWM 128/255 (50%)", status)
                self.assertIn("FAN_MODE:", status)
                self.assertIn("FAN_PATH:", status)
                # quiet ignores FAN_PWM=255 in status summary
                conf.write_text("FAN_MODE=quiet\nFAN_PWM=255\n")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    mod.cmd_status(types.SimpleNamespace())
                self.assertIn("quiet -> effective PWM 217/255 (85%)", buf.getvalue())
            finally:
                (mod.CONF, mod.EMERG_LOCK, mod.HEARTBEAT, mod.STOCK_HASHES,
                 mod.systemd_active, mod.collect_gpus) = old


if __name__ == "__main__":
    unittest.main()
