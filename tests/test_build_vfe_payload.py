#!/usr/bin/env python3
"""Offline stdlib-only tests for tools/build_vfe_payload.py.

Builds a synthetic V100-shaped VBIOS dump (no real firmware needed) to exercise
generic root/clock-programming discovery and fail-closed validation. When the
offline VBIOS fixtures are present (UNDERVOLTA_FIXTURE_DIR or the default local
path), also proves byte-identical output for the tested reference payloads.
"""
import importlib.machinery
import importlib.util
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
GENERATOR = REPO / "tools" / "build_vfe_payload.py"
_FIXTURE_ENV = os.environ.get("UNDERVOLTA_FIXTURE_DIR", "").strip()
FIXTURE_DIR = Path(_FIXTURE_ENV) if _FIXTURE_ENV else (Path(__file__).resolve().parent / "fixtures")
HAVE_FIXTURES = (FIXTURE_DIR / "gpu0_vbios_backup.rom").is_file() and \
                (FIXTURE_DIR / "gpu1_vbios_backup.rom").is_file() and \
                (FIXTURE_DIR / "undervolt_payloads").is_dir()

LEGACY_SIZE = 0x600
EFI_SIZE = 0x400
DATA_SIZE = 0x2000
TRAILER_SIZE = 0x400
VFE_COUNT = 44


def load_generator():
    loader = importlib.machinery.SourceFileLoader("build_vfe_payload_script", str(GENERATOR))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def make_synthetic_rom(prefix=0xA00, trailer=True, device=0x1DB4, vbios="88.00.4F.00.04"):
    """Create a minimal V100-shaped dump that passes every structural validation."""
    legacy_start = prefix
    efi_start = legacy_start + LEGACY_SIZE
    data_start = efi_start + EFI_SIZE
    trailer_start = data_start + DATA_SIZE
    total = data_start + DATA_SIZE + (TRAILER_SIZE if trailer else 0)
    blob = bytearray(total)
    if prefix:
        blob[0:4] = b"NVGI"

    def put_header(start, magic, vendor, dev, blocks, typ, last):
        hdr_off = 0x40
        hdr = start + hdr_off
        struct.pack_into("<H", blob, start + 0x18, hdr_off)
        blob[hdr:hdr + 4] = magic
        struct.pack_into("<HHHH", blob, hdr + 4, vendor, dev, 0, 0x18)
        struct.pack_into("<H", blob, hdr + 0x10, blocks)
        blob[hdr + 0x14] = typ
        blob[hdr + 0x15] = 0x80 if last else 0

    def data_raw(off_in_data):
        return LEGACY_SIZE + off_in_data

    # Legacy PCI image
    blob[legacy_start:legacy_start + 2] = b"\x55\xaa"
    put_header(legacy_start, b"PCIR", 0x10DE, device, LEGACY_SIZE // 512, 0x00, False)
    ver_text = ("Version %s \r\n\x00" % vbios).encode("ascii")
    blob[legacy_start + 0x300:legacy_start + 0x300 + len(ver_text)] = ver_text

    # BIT table with C and P tokens
    bit = legacy_start + 0x100
    blob[bit:bit + 4] = b"\xff\xb8BIT\x00"
    blob[bit + 8], blob[bit + 9], blob[bit + 10] = 12, 6, 2
    c_data_off, p_data_off = 0x200, 0x280
    blob[bit + 12:bit + 18] = struct.pack("<BBHH", ord("C"), 2, 0x40, c_data_off)
    blob[bit + 18:bit + 24] = struct.pack("<BBHH", ord("P"), 2, 0x40, p_data_off)
    blob[bit + 11] = (-(sum(blob[bit:bit + 11]) & 0xFF)) & 0xFF
    struct.pack_into("<I", blob, legacy_start + c_data_off + 0x0C, data_raw(0x400))  # clkprog
    struct.pack_into("<I", blob, legacy_start + p_data_off + 0x20, data_raw(0x800))  # VFE

    # EFI image
    blob[efi_start:efi_start + 2] = b"\x55\xaa"
    put_header(efi_start, b"PCIR", 0x10DE, device, EFI_SIZE // 512, 0x03, True)

    # NPDS data image (type 0xE0)
    blob[data_start:data_start + 2] = b"VN"
    put_header(data_start, b"NPDS", 0x10DE, 0x1D80, DATA_SIZE // 512, 0xE0, False)

    # Clock programming table: entry 1 names root 9 in its sub-entry 2 byte 0
    clk = data_start + 0x400
    blob[clk:clk + 8] = bytes((0x10, 8, 13, 3, 3, 4, 2, 1))
    for i, (flags, mhz, sub2) in enumerate(((0x01, 1080, (0x18, 0xFF)),
                                            (0xA0, 1912, (9, 0x28)),
                                            (0x22, 1912, (0xFF, 0xFF)))):
        e = clk + 8 + i * 27
        blob[e] = flags
        struct.pack_into("<H", blob, e + 1, mhz)
        blob[e + 25], blob[e + 26] = sub2

    # VFE table at data+0x800: root 9 (compare, MHz, unreferenced), slots 42+ free
    vfe = data_start + 0x800
    blob[vfe:vfe + 6] = bytes((0x30, 0x07, 0x19, 0x0F, 0x18, VFE_COUNT))
    base = vfe + 7 + 25 * 15
    for i in range(42):
        e = base + i * 24
        blob[e] = 1
        blob[e + 2] = 0xFF
    root = base + 9 * 24
    blob[root:root + 24] = bytes(24)
    blob[root] = 3
    blob[root + 1] = 8
    blob[root + 2] = 0xFF
    blob[root + 3:root + 11] = bytes.fromhex("ffff7fffffff7f7f")
    blob[root + 15] = 10
    blob[root + 16] = 11
    blob[root + 23] = 1
    free_slot = bytes((0, 0xFF, 0xFF)) + bytes(21)
    for i in range(42, VFE_COUNT):
        e = base + i * 24
        blob[e:e + 24] = free_slot

    # Trailer images: type 0x70 NPDS, leftover checksum like real dumps
    if trailer:
        blob[trailer_start:trailer_start + 2] = b"VN"
        put_header(trailer_start, b"NPDS", 0x10DE, 0x0000, TRAILER_SIZE // 512, 0x70, True)

    # Valid additive checksums on primary images
    for start, size in ((legacy_start, LEGACY_SIZE), (efi_start, EFI_SIZE), (data_start, DATA_SIZE)):
        blob[start + size - 1] = 0
        blob[start + size - 1] = (-(sum(blob[start:start + size - 1]) & 0xFF)) & 0xFF
    if trailer:
        blob[trailer_start + TRAILER_SIZE - 1] = 0x11
        if sum(blob[trailer_start:trailer_start + TRAILER_SIZE]) & 0xFF == 0:
            blob[trailer_start + TRAILER_SIZE - 1] ^= 1
    return blob


def make_synthetic_v100s_rom(vfe_version=0x30, clock_version=0x10, device=0x1DF6,
                             vbios="88.00.98.00.01", product=b"Tesla V100S-PCIE-32GB",
                             board=b"GV100 PG500 SKU 450 VGA VBIOS"):
    """Synthetic Tesla V100S-shaped dump with different image/table offsets, root and slot."""
    prefix = 0xA00
    legacy_size = 0x800
    efi_size = 0x600
    data_size = 0x3000
    trailer_size = 0x400
    legacy_start = prefix
    efi_start = legacy_start + legacy_size
    data_start = efi_start + efi_size
    trailer_start = data_start + data_size
    total = trailer_start + trailer_size
    blob = bytearray(total)
    blob[0:4] = b"NVGI"

    def put_header(start, magic, vendor, dev, blocks, typ, last):
        hdr_off = 0x40
        hdr = start + hdr_off
        struct.pack_into("<H", blob, start + 0x18, hdr_off)
        blob[hdr:hdr + 4] = magic
        struct.pack_into("<HHHH", blob, hdr + 4, vendor, dev, 0, 0x18)
        struct.pack_into("<H", blob, hdr + 0x10, blocks)
        blob[hdr + 0x14] = typ
        blob[hdr + 0x15] = 0x80 if last else 0

    def data_raw(off_in_data):
        return legacy_size + off_in_data

    blob[legacy_start:legacy_start + 2] = b"\x55\xaa"
    put_header(legacy_start, b"PCIR", 0x10DE, device, legacy_size // 512, 0x00, False)
    ver_text = ("Version %s \r\n\x00" % vbios).encode("ascii")
    blob[legacy_start + 0x420:legacy_start + 0x420 + len(ver_text)] = ver_text
    blob[legacy_start + 0x480:legacy_start + 0x480 + len(product) + 1] = product + b"\x00"
    blob[legacy_start + 0x520:legacy_start + 0x520 + len(board) + 1] = board + b"\x00"

    bit = legacy_start + 0x100
    blob[bit:bit + 4] = b"\xff\xb8BIT\x00"
    blob[bit + 8], blob[bit + 9], blob[bit + 10] = 12, 6, 2
    c_data_off, p_data_off = 0x200, 0x280
    blob[bit + 12:bit + 18] = struct.pack("<BBHH", ord("C"), 2, 0x40, c_data_off)
    blob[bit + 18:bit + 24] = struct.pack("<BBHH", ord("P"), 2, 0x40, p_data_off)
    blob[bit + 11] = (-(sum(blob[bit:bit + 11]) & 0xFF)) & 0xFF
    struct.pack_into("<I", blob, legacy_start + c_data_off + 0x0C, data_raw(0x600))   # clkprog
    struct.pack_into("<I", blob, legacy_start + p_data_off + 0x20, data_raw(0x1200))  # VFE

    blob[efi_start:efi_start + 2] = b"\x55\xaa"
    put_header(efi_start, b"PCIR", 0x10DE, device, efi_size // 512, 0x03, True)
    blob[data_start:data_start + 2] = b"VN"
    put_header(data_start, b"NPDS", 0x10DE, 0x1D80, data_size // 512, 0xE0, False)

    # Clock programming table: 5 entries, entry 3 (1597 MHz) names root 12
    clk = data_start + 0x600
    blob[clk:clk + 8] = bytes((clock_version, 8, 13, 5, 3, 4, 2, 1))
    clk_rows = ((0x01, 1080, (0x18, 0xFF)), (0x22, 1597, (0xFF, 0xFF)),
                (0x12, 540, (0xFF, 0xFF)), (0xA0, 1597, (12, 0x28)),
                (0x22, 1597, (0xFF, 0xFF)))
    for i, (flags, mhz, sub2) in enumerate(clk_rows):
        e = clk + 8 + i * 27
        blob[e] = flags
        struct.pack_into("<H", blob, e + 1, mhz)
        blob[e + 25], blob[e + 26] = sub2

    # VFE table at data+0x1200: root 12 (var 9), 56 slots, first free slot 47
    vfe = data_start + 0x1200
    count = 56
    blob[vfe:vfe + 6] = bytes((vfe_version, 0x07, 0x19, 0x0F, 0x18, count))
    base = vfe + 7 + 25 * 15
    for i in range(47):
        e = base + i * 24
        blob[e] = 1
        blob[e + 2] = 0xFF
    root = base + 12 * 24
    blob[root:root + 24] = bytes(24)
    blob[root] = 3
    blob[root + 1] = 9
    blob[root + 2] = 0xFF
    blob[root + 3:root + 11] = bytes.fromhex("ffff7fffffff7f7f")
    blob[root + 15] = 13
    blob[root + 16] = 14
    blob[root + 23] = 1
    free_slot = bytes((0, 0xFF, 0xFF)) + bytes(21)
    for i in range(47, count):
        blob[base + i * 24:base + i * 24 + 24] = free_slot

    blob[trailer_start:trailer_start + 2] = b"VN"
    put_header(trailer_start, b"NPDS", 0x10DE, 0x0000, trailer_size // 512, 0x70, True)

    for start, size in ((legacy_start, legacy_size), (efi_start, efi_size), (data_start, data_size)):
        blob[start + size - 1] = 0
        blob[start + size - 1] = (-(sum(blob[start:start + size - 1]) & 0xFF)) & 0xFF
    blob[trailer_start + trailer_size - 1] = 0x11
    if sum(blob[trailer_start:trailer_start + trailer_size]) & 0xFF == 0:
        blob[trailer_start + trailer_size - 1] ^= 1
    return blob


class BuildVfePayloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_generator()

    def test_synthetic_generic_layout_both_prefixes(self):
        mod = self.mod
        for prefix in (0xA00, 0):
            with self.subTest(prefix=prefix):
                blob = make_synthetic_rom(prefix=prefix)
                original = bytes(blob)
                payload, info = mod.build_payload(blob, 35, "88.00.4F.00.04")
                self.assertEqual(bytes(blob), original, "input buffer must not be mutated")
                self.assertEqual(info["dump_vbios"], "88.00.4F.00.04")
                self.assertEqual(info["root"], 9)
                self.assertEqual(info["slot"], 42)
                self.assertEqual(info["esize"], 24)
                self.assertEqual(info["prefix"], prefix)
                self.assertEqual(info["size"], len(blob) - prefix)
                self.assertEqual(len(payload), len(blob) - prefix)
                self.assertTrue(payload.startswith(b"\x55\xaa"))
                # expected edited image slice
                exp = bytearray(blob)
                exp[info["slot_off"]:info["slot_off"] + 24] = mod.vfe_constant_mhz(24, 8, 35.0)
                exp[info["link_off"]] = 42
                for start, size in ((prefix, LEGACY_SIZE),
                                    (prefix + LEGACY_SIZE, EFI_SIZE),
                                    (prefix + LEGACY_SIZE + EFI_SIZE, DATA_SIZE)):
                    exp[start + size - 1] = 0
                    exp[start + size - 1] = (-(sum(exp[start:start + size - 1]) & 0xFF)) & 0xFF
                self.assertEqual(payload, bytes(exp[prefix:]))
                # trailer bytes (including its pre-existing invalid checksum) are untouched
                if prefix == 0:
                    self.assertEqual(payload[-TRAILER_SIZE:], original[-TRAILER_SIZE:])
                else:
                    self.assertEqual(payload[-(TRAILER_SIZE):], original[-(TRAILER_SIZE):])
                # root link and constant equation in payload coordinates
                rel = info["link_off"] - prefix
                self.assertEqual(payload[rel], 42)
                slot_rel = info["slot_off"] - prefix
                self.assertEqual(payload[slot_rel:slot_rel + 24], mod.vfe_constant_mhz(24, 8, 35.0))
                # primary image checksums all sum to zero
                for start, size in ((0, LEGACY_SIZE),
                                    (LEGACY_SIZE, EFI_SIZE),
                                    (LEGACY_SIZE + EFI_SIZE, DATA_SIZE)):
                    self.assertEqual(sum(payload[start:start + size]) & 0xFF, 0)

    def test_offset_and_vbios_validation(self):
        mod = self.mod
        blob = make_synthetic_rom()
        for bad in (0, -5, 501, True, "35", 35.0):
            with self.assertRaises(mod.PayloadError):
                mod.build_payload(blob, bad)
        with self.assertRaises(mod.PayloadError) as cm:
            mod.build_payload(blob, 35, "88.00.8D.00.08")
        self.assertIn("does not match --vbios", str(cm.exception))
        # case-insensitive vBIOS match is accepted
        payload, _ = mod.build_payload(blob, 20, "88.00.4f.00.04")
        self.assertTrue(payload)

    def test_fail_closed_unsupported_layouts(self):
        mod = self.mod
        # wrong device ID
        blob = make_synthetic_rom(device=0x1DB9)
        with self.assertRaises(mod.PayloadError) as cm:
            mod.build_payload(blob, 20)
        self.assertIn("not a supported Tesla V100", str(cm.exception))

        # unsupported prefix size (0x200)
        blob0 = make_synthetic_rom(prefix=0)
        shifted = bytearray(0x200) + blob0
        with self.assertRaises(mod.PayloadError) as cm:
            mod.build_payload(shifted, 20)
        self.assertIn("prefix", str(cm.exception))

        # 0xA00 prefix without NVGI signature
        blob = make_synthetic_rom(prefix=0xA00)
        blob[0:4] = b"XXXX"
        with self.assertRaises(mod.PayloadError) as cm:
            mod.build_payload(blob, 20)
        self.assertIn("NVGI", str(cm.exception))

        # corrupt primary checksum
        blob = make_synthetic_rom()
        blob[0xA00 + LEGACY_SIZE - 2] ^= 0x01
        with self.assertRaises(mod.PayloadError) as cm:
            mod.build_payload(blob, 20)
        self.assertIn("checksum", str(cm.exception))

        # already-offset input dump (root next link set)
        blob = make_synthetic_rom()
        payload, _ = mod.build_payload(blob, 20)
        with self.assertRaises(mod.PayloadError) as cm:
            mod.build_payload(payload, 35)
        self.assertIn("already carries a GPC curve offset", str(cm.exception))

        # ambiguous GPC root: add a second unreferenced MHz compare equation
        blob = make_synthetic_rom()
        layout = mod.analyze_dump(blob)
        eq20 = layout["base"] + 20 * 24
        blob[eq20:eq20 + 24] = bytes(24)
        blob[eq20] = 3
        blob[eq20 + 1] = 8
        blob[eq20 + 2] = 0xFF
        blob[eq20 + 15] = 10
        blob[eq20 + 16] = 11
        blob[eq20 + 23] = 1
        # repair checksum so layout validation reaches root detection
        data_start = 0xA00 + LEGACY_SIZE + EFI_SIZE
        blob[data_start + DATA_SIZE - 1] = 0
        blob[data_start + DATA_SIZE - 1] = (-(sum(blob[data_start:data_start + DATA_SIZE - 1]) & 0xFF)) & 0xFF
        with self.assertRaises(mod.PayloadError) as cm:
            mod.build_payload(blob, 20)
        self.assertIn("expected exactly one unreferenced MHz compare equation", str(cm.exception))

        # unknown VFE prefix/dimensions
        blob = make_synthetic_rom()
        layout = mod.analyze_dump(blob)
        blob[layout["vfe"]] = 0x31
        data_start = 0xA00 + LEGACY_SIZE + EFI_SIZE
        blob[data_start + DATA_SIZE - 1] = 0
        blob[data_start + DATA_SIZE - 1] = (-(sum(blob[data_start:data_start + DATA_SIZE - 1]) & 0xFF)) & 0xFF
        with self.assertRaises(mod.PayloadError) as cm:
            mod.build_payload(blob, 20)
        self.assertIn("VFE table layout", str(cm.exception))

        # clock programming entry no longer names the root
        blob = make_synthetic_rom()
        clk = 0xA00 + LEGACY_SIZE + EFI_SIZE + 0x400
        blob[clk + 8 + 27 + 25] = 0x08
        blob[data_start + DATA_SIZE - 1] = 0
        blob[data_start + DATA_SIZE - 1] = (-(sum(blob[data_start:data_start + DATA_SIZE - 1]) & 0xFF)) & 0xFF
        with self.assertRaises(mod.PayloadError) as cm:
            mod.build_payload(blob, 20)
        self.assertIn("clock-programming entry naming GPC root", str(cm.exception))

        # dirty first free slot
        blob = make_synthetic_rom()
        layout = mod.analyze_dump(blob)
        blob[layout["slot_off"] + 5] = 0x77
        blob[data_start + DATA_SIZE - 1] = 0
        blob[data_start + DATA_SIZE - 1] = (-(sum(blob[data_start:data_start + DATA_SIZE - 1]) & 0xFF)) & 0xFF
        with self.assertRaises(mod.PayloadError) as cm:
            mod.build_payload(blob, 20)
        self.assertIn("no clean free VFE slot", str(cm.exception))

    def test_cli(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dump = root / "my_dump.rom"
            dump.write_bytes(make_synthetic_rom())
            out = root / "out.bin"
            r = subprocess.run([sys.executable, str(GENERATOR), "--dump", str(dump),
                                "--vbios", "88.00.4F.00.04", "--offset", "35", "--output", str(out)],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("payload written:", r.stdout)
            self.assertIn("NOTE: RAM-only", r.stdout)
            payload, info = self.mod.build_payload(dump.read_bytes(), 35, "88.00.4F.00.04")
            self.assertEqual(out.read_bytes(), payload)
            self.assertIn(info["sha256"], r.stdout)

            # vBIOS mismatch -> rc 2, no output
            bad_out = root / "bad.bin"
            r = subprocess.run([sys.executable, str(GENERATOR), "--dump", str(dump),
                                "--vbios", "88.00.8D.00.08", "--offset", "35", "--output", str(bad_out)],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 2)
            self.assertIn("does not match --vbios", r.stderr)
            self.assertFalse(bad_out.exists())

            # invalid offsets rejected by CLI
            for off in ("0", "-20", "501", "abc"):
                r = subprocess.run([sys.executable, str(GENERATOR), "--dump", str(dump),
                                    "--offset", off, "--output", str(bad_out)],
                                   capture_output=True, text=True)
                self.assertNotEqual(r.returncode, 0, "offset %s should be rejected" % off)
                self.assertFalse(bad_out.exists())

            # output must not overwrite the input dump
            r = subprocess.run([sys.executable, str(GENERATOR), "--dump", str(dump),
                                "--offset", "20", "--output", str(dump)],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 2)
            self.assertIn("must not overwrite", r.stderr)

            # missing dump
            r = subprocess.run([sys.executable, str(GENERATOR), "--dump", str(root / "missing.rom"),
                                "--offset", "20", "--output", str(bad_out)],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 2)
            self.assertIn("not found", r.stderr)

    def test_synthetic_v100s_generic_layout_and_model_hints(self):
        mod = self.mod
        blob = make_synthetic_v100s_rom()
        original = bytes(blob)
        info = mod.inspect_dump(blob, "88.00.98.00.01")
        self.assertTrue(info["ok"], info.get("error"))
        self.assertTrue(info["layout_ok"])
        self.assertEqual(info["model"], "V100S")
        self.assertEqual(info["model_hints"]["id_model"], "V100S")
        self.assertEqual(info["model_hints"]["string_model"], "V100S")
        self.assertFalse(info["model_hints"]["conflict"])
        self.assertEqual(info["product_string"], "Tesla V100S-PCIE-32GB")
        self.assertIn("GV100 PG500 SKU 450", info["board_string"])
        self.assertEqual(info["vbios"], "88.00.98.00.01")
        self.assertEqual(info["device"], 0x1DF6)
        self.assertEqual(info["root"], 12)
        self.assertEqual(info["slot"], 47)
        self.assertEqual(info["clock_entry"], 3)
        self.assertEqual(info["clock_mhz"], 1597)
        self.assertIn("Tesla V100S", mod.describe_model_hint(info["model_hints"]))

        payload, pinfo = mod.build_payload(blob, 100, "88.00.98.00.01")
        self.assertEqual(bytes(blob), original, "input buffer must not be mutated")
        self.assertEqual(pinfo["model"], "V100S")
        self.assertEqual(pinfo["dump_vbios"], "88.00.98.00.01")
        self.assertEqual(pinfo["root"], 12)
        self.assertEqual(pinfo["slot"], 47)
        self.assertEqual(pinfo["var"], 9)
        self.assertEqual(pinfo["size"], len(blob) - 0xA00)
        self.assertEqual(len(payload), len(blob) - 0xA00)
        self.assertEqual(payload[pinfo["link_off"] - 0xA00], 47)
        slot = pinfo["slot_off"] - 0xA00
        self.assertEqual(payload[slot:slot + 24], mod.vfe_constant_mhz(24, 9, 100.0))
        for start, size in ((0, 0x800), (0x800, 0x600), (0xE00, 0x3000)):
            self.assertEqual(sum(payload[start:start + size]) & 0xFF, 0)
        self.assertEqual(payload[-0x400:], original[-0x400:])
        # different offsets also work on the V100S-shaped layout
        for off in (20, 137, 500):
            p2, i2 = mod.build_payload(blob, off, "88.00.98.00.01")
            self.assertEqual(i2["offset"], off)
            self.assertEqual(p2[i2["slot_off"] - 0xA00:i2["slot_off"] - 0xA00 + 24],
                             mod.vfe_constant_mhz(24, 9, float(off)))

    def test_v100s_check_dump_and_cli(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dump = root / "v100s_dump.rom"
            dump.write_bytes(make_synthetic_v100s_rom())
            r = subprocess.run([sys.executable, str(GENERATOR), "--check-dump", str(dump),
                                "--vbios", "88.00.98.00.01"], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            out = r.stdout
            self.assertIn("model: Tesla V100S", out)
            self.assertIn("V100S note:", out)
            self.assertIn("UNTESTED", out)
            self.assertIn("layout: SUPPORTED Tesla V100S VFE layout", out)
            self.assertIn("PASS:", out)
            self.assertIn("device=0x1df6", out)
            out_bin = root / "out.bin"
            r = subprocess.run([sys.executable, str(GENERATOR), "--dump", str(dump),
                                "--vbios", "88.00.98.00.01", "--offset", "100",
                                "--output", str(out_bin)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("model: Tesla V100S", r.stdout)
            self.assertIn("UNTESTED", r.stdout)
            self.assertTrue(out_bin.is_file())
            self.assertEqual(out_bin.read_bytes(), self.mod.build_payload(dump.read_bytes(), 100,
                                                                           "88.00.98.00.01")[0])

    def test_v100s_unsupported_and_conflicting_layouts_fail_closed(self):
        mod = self.mod
        # unknown VFE version -> fail closed
        blob = make_synthetic_v100s_rom(vfe_version=0x31)
        with self.assertRaises(mod.PayloadError) as cm:
            mod.build_payload(blob, 100, "88.00.98.00.01")
        self.assertIn("VFE table layout", str(cm.exception))
        info = mod.inspect_dump(blob, "88.00.98.00.01")
        self.assertFalse(info["ok"])
        self.assertFalse(info["layout_ok"])
        self.assertEqual(info["model"], "V100S")
        # unknown clock-programming table version -> fail closed
        blob = make_synthetic_v100s_rom(clock_version=0x11)
        with self.assertRaises(mod.PayloadError) as cm:
            mod.build_payload(blob, 100, "88.00.98.00.01")
        self.assertIn("clock programming table layout", str(cm.exception))
        # conflicting hints: V100 PCI device ID with V100S board string
        blob = make_synthetic_v100s_rom(device=0x1DB4)
        with self.assertRaises(mod.PayloadError) as cm:
            mod.build_payload(blob, 100, "88.00.98.00.01")
        self.assertIn("conflicting model hints", str(cm.exception))
        info = mod.inspect_dump(blob, "88.00.98.00.01")
        self.assertFalse(info["ok"])
        self.assertTrue(info["model_hints"]["conflict"])
        # CLI check-dump reports FAIL/UNSUPPORTED and exits 2, writes nothing
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad.rom"
            p.write_bytes(make_synthetic_v100s_rom(vfe_version=0x31))
            r = subprocess.run([sys.executable, str(GENERATOR), "--check-dump", str(p)],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 2)
            self.assertIn("FAIL:", r.stdout)
            self.assertIn("layout: UNSUPPORTED", r.stdout)
            self.assertIn("model: Tesla V100S", r.stdout)
            self.assertEqual([x.name for x in Path(td).iterdir()], ["bad.rom"])

    def test_check_dump_synthetic(self):
        mod = self.mod
        blob = make_synthetic_rom()
        info = mod.inspect_dump(blob, "88.00.4F.00.04")
        self.assertTrue(info["ok"])
        self.assertTrue(info["layout_ok"])
        self.assertEqual(info["vbios"], "88.00.4F.00.04")
        self.assertEqual(info["vendor"], 0x10DE)
        self.assertEqual(info["device"], 0x1DB4)
        self.assertEqual(info["npds_device"], 0x1D80)
        self.assertEqual(info["trailers"], 1)
        self.assertEqual(info["root"], 9)
        self.assertEqual(info["slot"], 42)
        self.assertEqual(info["size"], len(blob))
        self.assertEqual(len(info["sha256"]), 64)
        # mismatched expected vBIOS: layout still supported but check fails
        info = mod.inspect_dump(blob, "88.00.8D.00.08")
        self.assertFalse(info["ok"])
        self.assertTrue(info["layout_ok"])
        self.assertFalse(info["vbios_match"])
        self.assertIn("does not match --vbios", info["error"])
        # unsupported device: reports IDs/vBIOS but layout fails closed
        bad = make_synthetic_rom(device=0x1DB9)
        info = mod.inspect_dump(bad)
        self.assertFalse(info["ok"])
        self.assertFalse(info["layout_ok"])
        self.assertEqual(info["vbios"], "88.00.4F.00.04")
        self.assertEqual(info["device"], 0x1DB9)
        self.assertIn("not a supported Tesla V100", info["error"])

    def test_check_dump_cli(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dump = root / "my_dump.rom"
            blob = make_synthetic_rom()
            dump.write_bytes(blob)
            r = subprocess.run([sys.executable, str(GENERATOR), "--check-dump", str(dump),
                                "--vbios", "88.00.4F.00.04"], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            out = r.stdout
            self.assertIn("PASS:", out)
            self.assertIn("vBIOS version: 88.00.4F.00.04", out)
            self.assertIn("model: Tesla V100", out)
            self.assertIn("PCI IDs: vendor=0x10de device=0x1db4", out)
            self.assertIn("NPDS chip=0x1d80", out)
            self.assertIn("size: %d bytes" % len(blob), out)
            self.assertIn(self.mod.hashlib.sha256(blob).hexdigest(), out)
            self.assertIn("layout: SUPPORTED", out)
            self.assertEqual(sorted(p.name for p in root.iterdir()), ["my_dump.rom"])
            # mismatch -> FAIL + rc 2, still no files written
            r = subprocess.run([sys.executable, str(GENERATOR), "--check-dump", str(dump),
                                "--vbios", "88.00.8D.00.08"], capture_output=True, text=True)
            self.assertEqual(r.returncode, 2)
            self.assertIn("FAIL:", r.stdout)
            self.assertIn("does NOT match --vbios 88.00.8D.00.08", r.stdout)
            self.assertEqual(sorted(p.name for p in root.iterdir()), ["my_dump.rom"])
            # unsupported -> FAIL + rc 2
            bad = root / "bad.rom"
            bad.write_bytes(make_synthetic_rom(device=0x1DB9))
            r = subprocess.run([sys.executable, str(GENERATOR), "--check-dump", str(bad)],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 2)
            self.assertIn("layout: UNSUPPORTED", r.stdout)
            self.assertIn("FAIL:", r.stdout)
            self.assertIn("PCI IDs: vendor=0x10de device=0x1db9", r.stdout)
            # missing -> rc 2 stderr error
            r = subprocess.run([sys.executable, str(GENERATOR), "--check-dump", str(root / "missing.rom")],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 2)
            self.assertIn("not found", r.stderr)
            # --check-dump cannot be combined with payload output options
            out_path = root / "should_not_exist.bin"
            r = subprocess.run([sys.executable, str(GENERATOR), "--check-dump", str(dump),
                                "--offset", "100", "--output", str(out_path)],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 2)
            self.assertFalse(out_path.exists())
            # build mode requires --dump/--offset/--output when not checking
            r = subprocess.run([sys.executable, str(GENERATOR)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 2)
            self.assertIn("--dump, --offset and --output are required", r.stderr)

    @unittest.skipUnless(HAVE_FIXTURES, "offline VBIOS/payload fixtures not present")
    def test_check_dump_real_fixtures(self):
        g0 = FIXTURE_DIR / "gpu0_vbios_backup.rom"
        g1 = FIXTURE_DIR / "gpu1_vbios_backup.rom"
        r = subprocess.run([sys.executable, str(GENERATOR), "--check-dump", str(g0),
                            "--vbios", "88.00.8D.00.08"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("PASS:", r.stdout)
        self.assertIn("vBIOS version: 88.00.8D.00.08", r.stdout)
        self.assertIn("device=0x1db4", r.stdout)
        self.assertIn("model: Tesla V100", r.stdout)
        self.assertIn("Tesla V100-PCIE-16GB", r.stdout)
        self.assertIn("GV100 PG500", r.stdout)
        r = subprocess.run([sys.executable, str(GENERATOR), "--check-dump", str(g1),
                            "--vbios", "88.00.4F.00.04"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("PASS:", r.stdout)
        self.assertIn("vBIOS version: 88.00.4F.00.04", r.stdout)
        self.assertIn("model: Tesla V100", r.stdout)
        r = subprocess.run([sys.executable, str(GENERATOR), "--check-dump", str(g1),
                            "--vbios", "88.00.8D.00.08"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("FAIL:", r.stdout)

    @unittest.skipUnless(HAVE_FIXTURES, "offline VBIOS/payload fixtures not present")
    def test_plus100_payload_hashes(self):
        mod = self.mod
        g0 = (FIXTURE_DIR / "gpu0_vbios_backup.rom").read_bytes()
        g1 = (FIXTURE_DIR / "gpu1_vbios_backup.rom").read_bytes()
        p0, _ = mod.build_payload(g0, 100, "88.00.8D.00.08")
        p1, _ = mod.build_payload(g1, 100, "88.00.4F.00.04")
        self.assertEqual(len(p0), 339968)
        self.assertEqual(len(p1), 327680)
        self.assertEqual(mod.hashlib.sha256(p0).hexdigest(),
                         "0e85df69ffbe1a830e09b823bd4c5e367335899e2988e30d95efe18019eab85a")
        self.assertEqual(mod.hashlib.sha256(p1).hexdigest(),
                         "e6cbc1438cc42c06fc084406b79171635b55c0218bdc08d2be8bdc87638efdb9")
        ref1 = FIXTURE_DIR / "undervolt_payloads" / "vfe_plus100.bin"
        if ref1.is_file():
            self.assertEqual(p1, ref1.read_bytes())

    @unittest.skipUnless(HAVE_FIXTURES, "offline VBIOS/payload fixtures not present")
    def test_arbitrary_offsets_both_tested_vbios(self):
        mod = self.mod
        cases = [("gpu0_vbios_backup.rom", "88.00.8D.00.08", "_gpu0"),
                 ("gpu1_vbios_backup.rom", "88.00.4F.00.04", "")]
        offsets = [20, 73, 100, 137, 200, 299, 300, 420, 500]
        for rom_name, vbios, suffix in cases:
            blob = (FIXTURE_DIR / rom_name).read_bytes()
            for off in offsets:
                with self.subTest(rom=rom_name, offset=off):
                    payload, info = mod.build_payload(blob, off, vbios)
                    self.assertEqual(len(payload), len(blob) - 0xA00)
                    self.assertEqual(info["dump_vbios"], vbios)
                    self.assertEqual(info["root"], 9)
                    self.assertEqual(info["slot"], 42)
                    # payload coordinates (prefix 0xA00 stripped)
                    self.assertEqual(payload[info["link_off"] - 0xA00], info["slot"])
                    slot = info["slot_off"] - 0xA00
                    self.assertEqual(payload[slot:slot + 24], mod.vfe_constant_mhz(24, info["var"], float(off)))
                    ref = FIXTURE_DIR / "undervolt_payloads" / ("vfe_plus%d%s.bin" % (off, suffix))
                    if ref.is_file():
                        self.assertEqual(payload, ref.read_bytes())
                    # CLI path works for the same arbitrary offset
                    with tempfile.TemporaryDirectory() as td:
                        out = Path(td) / "out.bin"
                        r = subprocess.run([sys.executable, str(GENERATOR),
                                            "--dump", str(FIXTURE_DIR / rom_name),
                                            "--vbios", vbios, "--offset", str(off),
                                            "--output", str(out)], capture_output=True, text=True)
                        self.assertEqual(r.returncode, 0, r.stderr)
                        self.assertEqual(out.read_bytes(), payload)

    @unittest.skipUnless(HAVE_FIXTURES, "offline VBIOS/payload fixtures not present")
    def test_reference_payloads_byte_identical(self):
        mod = self.mod
        cases = [
            ("gpu0_vbios_backup.rom", "88.00.8D.00.08", "_gpu0",
             [20, 35, 50, 150, 175, 200, 250, 300, 325, 350, 375, 400, 450, 500]),
            ("gpu1_vbios_backup.rom", "88.00.4F.00.04", "",
             [20, 35, 50, 75, 100, 125, 150, 175, 200, 250, 300, 325, 350, 375, 400, 450, 500]),
        ]
        proofs = 0
        for rom_name, vbios, suffix, offsets in cases:
            blob = (FIXTURE_DIR / rom_name).read_bytes()
            for off in offsets:
                ref = FIXTURE_DIR / "undervolt_payloads" / ("vfe_plus%d%s.bin" % (off, suffix))
                if not ref.is_file():
                    continue
                with self.subTest(rom=rom_name, offset=off):
                    payload, info = mod.build_payload(blob, off, vbios)
                    self.assertEqual(payload, ref.read_bytes())
                    self.assertEqual(info["dump_vbios"], vbios)
                    proofs += 1
        self.assertGreaterEqual(proofs, 10)
        # task-required offsets on both tested vBIOS versions
        for rom_name, vbios, suffix in (("gpu0_vbios_backup.rom", "88.00.8D.00.08", "_gpu0"),
                                        ("gpu1_vbios_backup.rom", "88.00.4F.00.04", "")):
            for off in (20, 35, 50, 200, 300):
                ref = FIXTURE_DIR / "undervolt_payloads" / ("vfe_plus%d%s.bin" % (off, suffix))
                if ref.is_file():
                    payload, _ = mod.build_payload((FIXTURE_DIR / rom_name).read_bytes(), off, vbios)
                    self.assertEqual(payload, ref.read_bytes())

    @unittest.skipUnless(HAVE_FIXTURES, "offline VBIOS/payload fixtures not present")
    def test_reference_full_rom_slices(self):
        mod = self.mod
        cases = [("gpu0_vbios_backup.rom", "88.00.8D.00.08", "gpu0", [35, 50]),
                 ("gpu1_vbios_backup.rom", "88.00.4F.00.04", "gpu1", [20, 35, 50])]
        for rom_name, vbios, tag, offsets in cases:
            blob = (FIXTURE_DIR / rom_name).read_bytes()
            for off in offsets:
                ref = FIXTURE_DIR / "undervolt_payloads" / ("%s_vbios_plus%d.rom" % (tag, off))
                if not ref.is_file():
                    continue
                with self.subTest(tag=tag, offset=off):
                    payload, _ = mod.build_payload(blob, off, vbios)
                    self.assertEqual(payload, ref.read_bytes()[0xA00:])


if __name__ == "__main__":
    unittest.main()
