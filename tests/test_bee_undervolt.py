#!/usr/bin/env python3
"""Offline stdlib-only tests for scripts/bee-undervolt helper logic.

No GPU, root, systemd or nvidia-smi required. Run with:
  python -m unittest discover -s tests -p "test_bee_undervolt.py" -v
"""
import hashlib
import importlib.machinery
import importlib.util
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "bee-undervolt"
CUDA_SRC = REPO / "scripts" / "stress" / "bee_gpu_stress.cu"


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
        for path in (SCRIPT, CUDA_SRC):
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

    def test_plan_payloads_manifest_and_explicit(self):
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
            plan = mod.plan_payloads(gpus, manifest, root, 200, 300)
            self.assertEqual([p["idx"] for p in plan], [0, 1])
            self.assertEqual(plan[0]["bdf"], "0000:02:00.0")
            self.assertEqual(plan[0]["dest_name"], "gpu0_vfe_plus200.bin")
            self.assertEqual(plan[1]["dest_name"], "gpu1_vfe_plus300.bin")
            self.assertEqual(plan[1]["sha"], sha1)
            # explicit payload for GPU1, manifest for GPU0
            plan = mod.plan_payloads(gpus, manifest, root, 200, 300, "", str(p1))
            self.assertTrue(plan[1]["explicit"])
            self.assertEqual(plan[1]["offset"], 300)
            # a manifest payload whose filename lacks the gpu prefix gets one
            manifest2 = dict(manifest)
            manifest2[("88.00.4F.00.04", 300, "1")] = ("custom.bin", sha1, sz1)
            (root / "custom.bin").write_bytes(b"GPU1PAYLOAD!")
            plan = mod.plan_payloads(gpus, manifest2, root, 200, 300)
            self.assertEqual(plan[1]["dest_name"], "gpu1_custom.bin")

    def test_plan_payloads_errors(self):
        mod = self.mod
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            p0, sha0, sz0 = self._make_payload(root, "p0.bin", b"payload")
            manifest = {("88.00.8D.00.08", 200, "0"): (p0.name, sha0, sz0)}
            gpu = {"index": "0", "name": "Tesla V100-PCIE-16GB", "vbios_version": "88.00.8D.00.08",
                   "pci.bus_id": "00000000:02:00.0"}
            # wrong vbios / offset
            with self.assertRaises(mod.UndervoltError):
                mod.plan_payloads([gpu], manifest, root, 250, 300)
            # non-V100
            bad = dict(gpu, name="GeForce RTX 4090")
            with self.assertRaises(mod.UndervoltError):
                mod.plan_payloads([bad], manifest, root, 200, 300)
            # non-positive offset
            with self.assertRaises(mod.UndervoltError):
                mod.plan_payloads([gpu], manifest, root, 0, 300)
            with self.assertRaises(mod.UndervoltError):
                mod.plan_payloads([gpu], manifest, root, 200, -5)
            # sha mismatch
            manifest_bad = {("88.00.8D.00.08", 200, "0"): (p0.name, "00" * 32, sz0)}
            with self.assertRaises(mod.UndervoltError):
                mod.plan_payloads([gpu], manifest_bad, root, 200, 300)
            # size mismatch
            manifest_sz = {("88.00.8D.00.08", 200, "0"): (p0.name, sha0, sz0 + 1)}
            with self.assertRaises(mod.UndervoltError):
                mod.plan_payloads([gpu], manifest_sz, root, 200, 300)
            # missing payload file
            manifest_missing = {("88.00.8D.00.08", 200, "0"): ("nope.bin", sha0, sz0)}
            with self.assertRaises(mod.UndervoltError):
                mod.plan_payloads([gpu], manifest_missing, root, 200, 300)
            # path traversal rejected
            manifest_trav = {("88.00.8D.00.08", 200, "0"): ("../p0.bin", sha0, sz0)}
            with self.assertRaises(mod.UndervoltError):
                mod.plan_payloads([gpu], manifest_trav, root, 200, 300)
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


if __name__ == "__main__":
    unittest.main()
