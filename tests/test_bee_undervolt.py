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
FIXTURE_DIR = Path(os.environ.get("UNDERVOLTA_FIXTURE_DIR", r"C:\Users\gabri\v100-offline"))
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
        self.assertNotIn("GPU3_BDF", out)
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
        self.assertEqual(mod.DEFAULT_GPU0_OFFSET, 20)
        self.assertEqual(mod.DEFAULT_GPU1_OFFSET, 35)
        ap = mod.build_parser()
        a = ap.parse_args(["autoconfig"])
        self.assertEqual(a.gpu0_offset, 20)
        self.assertEqual(a.gpu1_offset, 35)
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


if __name__ == "__main__":
    unittest.main()
