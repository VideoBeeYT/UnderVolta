#!/usr/bin/env python3
"""Build a RAM-only Tesla V100/V100S VFE undervolt payload from the user's OWN vBIOS dump.

Stdlib only. Input: a full VBIOS dump of a Tesla V100 or V100S (nvflash --save,
nvidia-smi --gpu-rom-dump, or /sys/bus/pci/devices/<BDF>/rom). Output: the
payload for the Linux driver's per-GPU /proc/driver/nvidia/gpus/<BDF>/registry
`vbios=` key: the dump with its 0xA00 NVGI prefix stripped (if present) and a
constant-MHz equation linked from the GPC VF-curve root in the VFE table.

This tool NEVER writes vBIOS flash. It only edits an in-memory copy of the dump
and saves the resulting payload file. Loading it into RAM is done separately by
UnderVolta's injector (v100-vfe-undervolt.sh).

Mechanism (validated byte-for-byte against the tested GPU0 vBIOS
88.00.8D.00.08 and GPU1 vBIOS 88.00.4F.00.04 reference payloads):
  1. Locate the unique legacy PCI image, contiguous EFI image, NPDS data
     images (type 0xE0) and any trailing type 0x70 images.
  2. Parse the legacy image's BIT table and resolve the P (performance) and
     C (clocks) tokens using the same raw-pointer rule as the driver/vix tools
     (pointers >= legacy image size are offset by the EFI image size).
  3. Read the VFE table at P+0x20, validate the Volta V100/V100S layout
     (VFE version 0x30, 25-byte variables, 24-byte equations; header size and
     variable count read structurally), locate the unique unreferenced compare
     equation with MHz output (the GPC curve root), and cross-check that
     exactly one clock-programming entry (C+0x0c, v0x10 table) names it in its
     secondary sub-entry.
  4. Require the input dump to be stock for that field (root next link empty),
     write a constant-MHz equation (type 1 on the root variable, min=max=offset,
     zero slopes) into the first clean free slot, and point the root's next
     link at that slot.
  5. Recompute the additive checksum byte of every image whose checksum was
     valid in the input (all primary-chain images; invalid trailing 0x70
     trailer images are left untouched exactly as in stock dumps).
  6. Strip the prefix (0xA00 for a full dump, or 0 for an already stripped
     image) and save the payload; exit 0 only if every validation passed.

`--check-dump FILE [--vbios VER]` inspects a dump read-only (no payload written)
and prints size, SHA-256, vBIOS version, PCI IDs, V100 vs V100S model hints
(PCI device ID 0x1DF6 / board+product strings), layout support and PASS/FAIL.

Tesla V100S (PCI device ID 0x1DF6, GV100 sm_70) uses the same VFE undervolt
mechanism, but NO real V100S dump has been validated against this tool and no
V100S reference payload hashes exist. V100S dumps are accepted only if they
pass every structural check; generated V100S payloads are UNTESTED and must be
validated with verify + stress/calibrate. HBM memory clocks are never touched.

Fail-closed limitations (deliberately rejected with a clear error):
  - Unknown legacy device IDs outside the Tesla V100/V100S family
    (0x1DB1..0x1DB8, 0x1DF5, 0x1DF6).
  - Conflicting model hints (e.g. V100 PCI ID with a V100S board string).
  - Dumps with more than one legacy PCI image (multi-chain / ambiguous dumps),
    non-contiguous or missing EFI/data images, non-V100/V100S NPDS identity, or
    unexpected extra images.
  - Non-0/0xA00 prefixes, or a 0xA00 prefix without the NVGI header signature.
  - VFE tables not matching the validated Volta V100/V100S layout, or clock
    programming tables that are not version 0x10 with a clean GPC entry.
  - Ambiguous GPC roots (zero or multiple unreferenced MHz compare nodes), or
    a root not named by exactly one clock-programming entry.
  - Dumps already carrying a non-zero GPC curve offset (not stock for this
    field), missing/ambiguous "Version XX.XX.XX.XX.XX" string, bad primary
    image checksums, or --vbios not matching the dump's own version string.
Only the two reference V100 vBIOS versions above have been proven byte-exact;
other V100/V100S dumps are accepted only if they pass every structural check.
"""
import argparse
import hashlib
import os
import re
import struct
import sys
from pathlib import Path

VFE_PREFIX = bytes.fromhex("30 07 19 0f 18")
V100S_DEVICE_IDS = (0x1DF6,)
# Tesla V100 family (incl. 0x1DF5 SXM2 variant and 0x1DF6 Tesla V100S PCIe 32GB).
V100_DEVICE_IDS = (0x1DB1, 0x1DB2, 0x1DB3, 0x1DB4, 0x1DB5, 0x1DB6, 0x1DB7, 0x1DB8,
                   0x1DF5, 0x1DF6)
GPC_CURVE_OFFSET_LIMIT = 500
PRIMARY_TYPES = (0x00, 0x03, 0xE0)
TRAILER_TYPE = 0x70
VERSION_RE = re.compile(rb"Version ([0-9A-Fa-f]{2}(?:\.[0-9A-Fa-f]{2}){4})")
PRODUCT_RE = re.compile(rb"Tesla V100S?[A-Za-z0-9_.-]{0,40}")
BOARD_RE = re.compile(rb"GV100 [A-Za-z0-9 ._-]{1,60}")
V100S_STRING_RE = re.compile(rb"V100S")
V100_STRING_RE = re.compile(rb"Tesla V100(?:-| |$|[^A-Za-z0-9])")


class PayloadError(Exception):
    pass


def _u16(blob, at):
    if at < 0 or at + 2 > len(blob):
        raise PayloadError("read outside image at 0x%x" % at)
    return struct.unpack_from("<H", blob, at)[0]


def _u32(blob, at):
    if at < 0 or at + 4 > len(blob):
        raise PayloadError("read outside image at 0x%x" % at)
    return struct.unpack_from("<I", blob, at)[0]


def scan_images(blob):
    """Return all PCI/NPDS images in a dump, rejecting overlaps/bad headers."""
    images = []
    for start in range(0, max(0, len(blob) - 0x1A + 1), 512):
        sig = blob[start:start + 2]
        if sig not in (b"\x55\xaa", b"VN"):
            continue
        hdr = start + _u16(blob, start + 0x18)
        magic = b"PCIR" if sig == b"\x55\xaa" else b"NPDS"
        if blob[hdr:hdr + 4] != magic:
            continue
        if hdr < start + 0x1A or hdr + 0x18 > len(blob):
            raise PayloadError("invalid image header at 0x%x" % start)
        vendor, device, _, header_size = struct.unpack_from("<HHHH", blob, hdr + 4)
        size = _u16(blob, hdr + 0x10) * 512
        end = start + size
        if header_size < 0x18 or not size or end > len(blob) or hdr + header_size > end:
            raise PayloadError("truncated or invalid image at 0x%x" % start)
        images.append({
            "start": start, "end": end, "size": size, "vendor": vendor, "device": device,
            "type": blob[hdr + 0x14], "last": bool(blob[hdr + 0x15] & 0x80),
            "kind": "pcir" if magic == b"PCIR" else "npds", "header": hdr,
        })
    if not images:
        raise PayloadError("no NVIDIA PCI/NPDS images found (is this a VBIOS dump?)")
    images.sort(key=lambda x: x["start"])
    for a, b in zip(images, images[1:]):
        if a["end"] > b["start"]:
            raise PayloadError("overlapping images at 0x%x and 0x%x" % (a["start"], b["start"]))
    return images


def find_primary_chain(blob, images):
    """Select the single primary V100 chain and return (legacy, efi, data, trailer, prefix)."""
    legacy_list = [im for im in images
                   if im["kind"] == "pcir" and im["vendor"] == 0x10DE and im["type"] == 0x00]
    if len(legacy_list) != 1:
        raise PayloadError(
            "expected exactly one legacy PCI image, found %d (multi-chain or unusual dump; "
            "use a single full dump from nvflash --save or the PCI rom file)" % len(legacy_list))
    legacy = legacy_list[0]
    prefix = legacy["start"]
    if prefix not in (0, 0xA00):
        raise PayloadError("unsupported ROM prefix 0x%x before legacy image (expected 0 or 0xA00)" % prefix)
    if prefix == 0xA00 and blob[:4] != b"NVGI":
        raise PayloadError("dump has a 0xA00 prefix but no NVGI header signature; unsupported layout")
    if legacy["device"] not in V100_DEVICE_IDS:
        raise PayloadError(
            "legacy PCI device ID 0x%04x is not a supported Tesla V100/V100S ID (%s); refusing"
            % (legacy["device"], ", ".join("0x%04x" % x for x in V100_DEVICE_IDS)))
    if legacy["device"] & 0xFF80 != 0x1D80:
        raise PayloadError("unsupported GV100-family device ID 0x%04x" % legacy["device"])
    by_start = {im["start"]: im for im in images}
    efi = by_start.get(legacy["end"])
    if efi is None or efi["kind"] != "pcir" or efi["type"] != 0x03 or efi["vendor"] != 0x10DE:
        raise PayloadError("legacy image is not followed by a contiguous NVIDIA EFI (type 0x03) image")
    if efi["device"] not in (0, legacy["device"]):
        raise PayloadError("EFI image PCI identity disagrees with the legacy image")
    data = []
    cursor = efi["end"]
    while cursor in by_start:
        im = by_start[cursor]
        if im["kind"] != "npds" or im["type"] != 0xE0 or im["vendor"] != 0x10DE:
            break
        if im["device"] & 0xFF80 != legacy["device"] & 0xFF80:
            raise PayloadError("NPDS data image chip identity disagrees with the legacy image")
        data.append(im)
        cursor = im["end"]
    if not data:
        raise PayloadError("no contiguous NPDS data image (type 0xE0) follows the EFI image")
    trailer = []
    for im in images:
        if im["start"] < cursor:
            continue
        if im["kind"] != "npds" or im["type"] != TRAILER_TYPE or im["vendor"] != 0x10DE:
            raise PayloadError("unexpected extra image (type 0x%02x at 0x%x); unsupported dump layout"
                               % (im["type"], im["start"]))
        trailer.append(im)
    return legacy, efi, data, trailer, prefix


def parse_bit(blob, legacy):
    """Parse the unique BIT table in the legacy image (same rules as vix structure.parse_bit)."""
    start, end = legacy["start"], legacy["end"]
    at, candidates = start, []
    while True:
        at = blob.find(b"\xff\xb8BIT\x00", at, end)
        if at < 0:
            break
        if at + 12 > end:
            raise PayloadError("truncated BIT header at 0x%x" % at)
        hs, ts, count = blob[at + 8], blob[at + 9], blob[at + 10]
        if hs < 12 or ts < 6 or not count or at + hs + ts * count > end:
            raise PayloadError("invalid BIT table dimensions at 0x%x" % at)
        if sum(blob[at:at + hs]) & 0xFF:
            raise PayloadError("BIT header checksum failed at 0x%x" % at)
        tokens = {}
        for i in range(count):
            tid, version, size, pointer = struct.unpack_from("<BBHH", blob, at + hs + i * ts)
            key = chr(tid)
            if key in tokens:
                raise PayloadError("duplicate BIT token ID %r" % key)
            if pointer + size > legacy["size"]:
                raise PayloadError("BIT token %r points outside the legacy image" % key)
            tokens[key] = {"version": version, "size": size, "data": start + pointer}
        candidates.append(tokens)
        at += 1
    if len(candidates) != 1:
        raise PayloadError("expected exactly one BIT table in the legacy image, found %d" % len(candidates))
    return candidates[0]


def resolve_pointer(blob, legacy, efi, raw, what):
    if not raw:
        raise PayloadError("%s pointer is absent" % what)
    at = legacy["start"] + raw
    if raw >= legacy["size"]:
        if efi is None:
            raise PayloadError("%s pointer 0x%x needs the EFI image" % (what, raw))
        at += efi["size"]
    if at < 0 or at >= len(blob):
        raise PayloadError("%s pointer 0x%x resolves outside the dump" % (what, raw))
    return at


def read_table_pointer(blob, legacy, efi, tokens, token, offset, what):
    entry = tokens.get(token)
    if not entry:
        raise PayloadError("BIT token %r is missing (needed for %s)" % (token, what))
    if token in ("P", "C") and entry["version"] != 2:
        raise PayloadError("unsupported BIT token %r version %d" % (token, entry["version"]))
    if offset < 0 or offset + 4 > entry["size"]:
        raise PayloadError("%s pointer offset 0x%x is outside BIT token %r" % (what, offset, token))
    raw = _u32(blob, entry["data"] + offset)
    return resolve_pointer(blob, legacy, efi, raw, what)


def owner_image(primary, at, size, what):
    owners = [im for im in primary if im["start"] <= at and at + size <= im["end"]]
    if len(owners) != 1:
        raise PayloadError("%s at 0x%x (size 0x%x) is outside or crosses a primary image boundary"
                           % (what, at, size))
    return owners[0]


def vfe_referrers(blob, base, size, count):
    """Equation index -> reference count (next links, min/max and compare children/criterion)."""
    none = 0xFF
    refs = {}
    for i in range(count):
        e = blob[base + size * i:base + size * (i + 1)]
        if len(e) != size:
            raise PayloadError("VFE equation %d is truncated" % i)
        kind = e[0]
        if kind not in (0, 1, 2, 3, 4, 7):
            raise PayloadError("unreviewed VFE equation kind %d at index %d" % (kind, i))
        if kind == 0:
            continue
        links = [e[2]]
        if kind == 2:
            links += [e[11], e[12]]
        elif kind == 3:
            links += [e[15], e[16]]
            if e[23] & 0x10:
                links.append(e[11] | (e[12] << 8))
        for x in links:
            if x != none:
                refs[x] = refs.get(x, 0) + 1
    return refs


def vfe_free_slot(size):
    return bytes((0, 0xFF, 0xFF)) + bytes(20) + (bytes((0, 0xFF)) if size == 25 else bytes(1))


def vfe_constant_mhz(size, var, value):
    return (bytes((1, var, 0xFF)) + struct.pack("<5f", value, value, value, 0.0, 0.0)
            + bytes((1,)) + (bytes((0xFF,)) if size == 25 else b""))


def read_dump_vbios(blob, legacy):
    hits = VERSION_RE.findall(blob[legacy["start"]:legacy["end"]])
    versions = sorted(set(h.decode("ascii").upper() for h in hits))
    if len(versions) != 1:
        raise PayloadError(
            "could not uniquely read the vBIOS version string from the legacy image "
            "(found %s); cannot validate --vbios" % (", ".join(versions) if versions else "none"))
    return versions[0]


def device_model_hint(device):
    if device in V100S_DEVICE_IDS:
        return "V100S"
    if device in V100_DEVICE_IDS:
        return "V100"
    return None


def extract_board_strings(blob):
    """Best-effort product/board strings from a VBIOS dump (for model hints only)."""
    product = None
    board = None
    m = PRODUCT_RE.search(blob)
    if m:
        product = m.group(0).decode("ascii", "replace").strip()
    m = BOARD_RE.search(blob)
    if m:
        board = m.group(0).decode("ascii", "replace").strip()
    return product, board


def detect_model_hints(blob, device=None):
    """Identify Tesla V100 vs V100S hints from PCI device ID and board/product strings.

    Returns dict(id_model, string_model, model, conflict, product_string, board_string).
    Model hints are informational for --check-dump; payload generation uses the
    structural VFE/clock-table validation and fails closed on conflicting hints.
    """
    id_model = device_model_hint(device)
    product, board = extract_board_strings(blob)
    string_model = None
    if V100S_STRING_RE.search(blob) or (product and "V100S" in product.upper()):
        string_model = "V100S"
    elif V100_STRING_RE.search(blob) or (product and product.upper().startswith("TESLA V100")):
        string_model = "V100"
    model = id_model or string_model
    conflict = bool(id_model and string_model and id_model != string_model)
    return {
        "id_model": id_model, "string_model": string_model, "model": model,
        "conflict": conflict, "product_string": product, "board_string": board,
    }


def describe_model_hint(hints):
    """Human-readable model hint line for --check-dump / messages."""
    parts = []
    if hints.get("id_model"):
        parts.append("PCI device ID indicates %s" % hints["id_model"])
    if hints.get("product_string"):
        parts.append("board product string '%s'" % hints["product_string"])
    elif hints.get("board_string"):
        parts.append("board descriptor '%s'" % hints["board_string"])
    if hints.get("conflict"):
        return "CONFLICT (%s: %s vs %s)" % (
            "; ".join(parts), hints.get("id_model"), hints.get("string_model"))
    if hints.get("model"):
        extra = ""
        if hints.get("board_string") and hints.get("product_string"):
            extra = "; descriptor '%s'" % hints["board_string"]
        return "Tesla %s (%s%s)" % (hints["model"], "; ".join(parts) if parts else "hint", extra)
    if parts:
        return "unknown/unsupported model (%s)" % "; ".join(parts)
    return "unknown (no V100/V100S PCI ID or board string hint found)"


def analyze_dump(blob, requested_vbios=None):
    """Locate all editable structures and validate the dump; return a layout dict."""
    images = scan_images(blob)
    legacy, efi, data, trailer, prefix = find_primary_chain(blob, images)
    primary = [legacy, efi] + data
    dump_vbios = read_dump_vbios(blob, legacy)
    if requested_vbios is not None:
        want = str(requested_vbios).strip().upper()
        if want != dump_vbios:
            raise PayloadError("dump vBIOS %s does not match --vbios %s; refusing to build a payload "
                               "for the wrong firmware" % (dump_vbios, requested_vbios))

    hints = detect_model_hints(blob, legacy["device"])
    if hints["conflict"]:
        raise PayloadError(
            "conflicting model hints: PCI device ID 0x%04x indicates %s but board/product string "
            "indicates %s (%s); refusing to guess the model/firmware"
            % (legacy["device"], hints["id_model"], hints["string_model"],
               hints.get("product_string") or hints.get("board_string") or "V100S/V100 string"))

    tokens = parse_bit(blob, legacy)
    vfe = read_table_pointer(blob, legacy, efi, tokens, "P", 0x20, "VFE table")
    # V100/V100S (Volta GV100) use VFE version 0x30, 25-byte variables, 24-byte equations.
    # Header size / variable count are read from the table and validated structurally so a
    # V100S firmware with a slightly different header/count is still handled; any other
    # version/variable/equation layout fails closed.
    if (vfe + 6 > len(blob) or blob[vfe] != 0x30 or blob[vfe + 2] != 0x19
            or blob[vfe + 4] != 0x18):
        raise PayloadError(
            "unsupported VFE table layout at 0x%x (expected Volta/V100-class version 0x30, "
            "25-byte variables, 24-byte equations; header %s); refusing"
            % (vfe, blob[vfe:vfe + 6].hex(" ") if vfe + 6 <= len(blob) else "truncated"))
    hs, var_size, var_count, esize, count = blob[vfe + 1:vfe + 6]
    if not (4 <= hs <= 32 and var_size == 25 and 1 <= var_count <= 64 and esize == 24):
        raise PayloadError("unsupported VFE dimensions header=%d vars=%dx%d entry=%d"
                           % (hs, var_size, var_count, esize))
    if not (16 <= count <= 250):
        raise PayloadError("unsupported VFE equation count %d" % count)
    base = vfe + hs + var_size * var_count
    vfe_end = base + esize * count
    if vfe_end > len(blob):
        raise PayloadError("VFE table at 0x%x extends past the dump" % vfe)
    owner_image(primary, vfe, vfe_end - vfe, "VFE table")

    refs = vfe_referrers(blob, base, esize, count)
    roots = []
    for i in range(count):
        at = base + esize * i
        e = blob[at:at + esize]
        if e[0] == 3 and (e[23] & 15) == 1 and not refs.get(i):
            roots.append(i)
    if len(roots) != 1:
        raise PayloadError(
            "expected exactly one unreferenced MHz compare equation (GPC curve root) in VFE, found %d; "
            "unsupported VFE layout" % len(roots))
    root = roots[0]
    root_off = base + esize * root
    root_eq = blob[root_off:root_off + esize]
    var = root_eq[1]
    if var >= var_count:
        raise PayloadError("GPC root variable %d is outside the VFE variable table" % var)
    if root_eq[2] != 0xFF or (len(root_eq) > 24 and root_eq[24] not in (0, 0xFF)):
        raise PayloadError(
            "input dump already carries a GPC curve offset link (not a stock dump for this field); "
            "supply a stock vBIOS dump")
    link_off = root_off + 2

    # Cross-check the clock programming table (C+0x0c) names the same root.
    clk = read_table_pointer(blob, legacy, efi, tokens, "C", 0x0C, "clock programming table")
    if clk + 8 > len(blob):
        raise PayloadError("clock programming table at 0x%x is truncated" % clk)
    ver, chs, cesize, ccount, c1, s1, c2, s2 = blob[clk:clk + 8]
    if ver != 0x10 or chs != 8 or cesize < 3 or not ccount or s2 != 1 or c2 < 1:
        raise PayloadError("unsupported clock programming table layout at 0x%x "
                           "(ver=0x%02x hdr=%d entry=%d count=%d)" % (clk, ver, chs, cesize, ccount))
    stride = cesize + c1 * s1 + c2 * s2
    clk_end = clk + chs + stride * ccount
    if stride <= 0 or clk_end > len(blob):
        raise PayloadError("clock programming table at 0x%x extends past the dump" % clk)
    owner_image(primary, clk, clk_end - clk, "clock programming table")
    sub2_off = cesize + c1 * s1
    named = []
    for i in range(ccount):
        e = clk + chs + stride * i
        eq_index = blob[e + sub2_off]
        if eq_index == root:
            named.append({"index": i, "offset": e, "flags": blob[e], "mhz": _u16(blob, e + 1)})
    if len(named) != 1:
        raise PayloadError("expected exactly one clock-programming entry naming GPC root %d, found %d; "
                           "unsupported layout" % (root, len(named)))
    gpc_entry = named[0]
    if not gpc_entry["mhz"]:
        raise PayloadError("GPC clock-programming entry has zero MHz")

    slot = next((i for i in range(count) if blob[base + esize * i] == 0), None)
    if slot is None or slot >= 0xFF:
        raise PayloadError("no free VFE equation slot available for the GPC curve offset")
    slot_off = base + esize * slot
    if refs.get(slot) or blob[slot_off:slot_off + esize] != vfe_free_slot(esize):
        raise PayloadError("no clean free VFE slot available (first free slot %d is referenced or dirty)" % slot)

    # Validate checksums of all primary chain images up front.
    for im in primary:
        if sum(blob[im["start"]:im["end"]]) & 0xFF:
            raise PayloadError("primary image [0x%x:0x%x] has an invalid additive checksum; "
                               "dump is corrupt or modified" % (im["start"], im["end"]))

    return {
        "images": images, "primary": primary, "trailer": trailer, "prefix": prefix,
        "legacy": legacy, "efi": efi, "data": data, "tokens": tokens, "dump_vbios": dump_vbios,
        "model_hints": hints,
        "vfe": vfe, "base": base, "esize": esize, "count": count, "root": root,
        "root_off": root_off, "var": var, "link_off": link_off, "slot": slot, "slot_off": slot_off,
        "clock_table": clk, "gpc_clock_entry": gpc_entry,
    }


def build_payload(blob, offset, requested_vbios=None):
    """Return (payload_bytes, info_dict). Raises PayloadError on any unsupported dump."""
    if not isinstance(offset, int) or isinstance(offset, bool) or offset <= 0:
        raise PayloadError("offset must be a positive integer MHz-equivalent value")
    if offset > GPC_CURVE_OFFSET_LIMIT:
        raise PayloadError("offset +%d exceeds the reviewed limit +%d" % (offset, GPC_CURVE_OFFSET_LIMIT))
    layout = analyze_dump(blob, requested_vbios)
    esize, slot_off, slot = layout["esize"], layout["slot_off"], layout["slot"]
    link_off = layout["link_off"]
    out = bytearray(blob)
    c_eq = vfe_constant_mhz(esize, layout["var"], float(offset))
    out[slot_off:slot_off + esize] = c_eq
    out[link_off] = slot

    checksum_fixed = []
    for im in layout["images"]:
        s, e = im["start"], im["end"]
        if sum(blob[s:e]) & 0xFF:
            # Invalid input checksum (only possible on trailing 0x70 trailer images):
            # leave untouched so output matches the tested stock payloads byte-for-byte.
            continue
        old = out[e - 1]
        new = (256 - (sum(out[s:e - 1]) & 0xFF)) & 0xFF
        out[e - 1] = new
        if sum(out[s:e]) & 0xFF:
            raise PayloadError("internal error: checksum repair failed for image [0x%x:0x%x]" % (s, e))
        if old != new:
            checksum_fixed.append((s, e, old, new))

    changed = {i for i in range(len(blob)) if blob[i] != out[i]}
    allowed = set(range(slot_off, slot_off + esize)) | {link_off}
    allowed.update(im["end"] - 1 for im in layout["images"] if not (sum(blob[im["start"]:im["end"]]) & 0xFF))
    unexpected = changed - allowed
    if unexpected:
        raise PayloadError("internal error: unexpected byte change at 0x%x" % min(unexpected))

    # Final verification on the edited image.
    if out[link_off] != slot or out[slot_off:slot_off + esize] != c_eq:
        raise PayloadError("internal error: GPC link/slot verification failed")
    for im in layout["primary"]:
        if sum(out[im["start"]:im["end"]]) & 0xFF:
            raise PayloadError("internal error: primary image checksum mismatch after edit")

    prefix = layout["prefix"]
    payload = bytes(out[prefix:])
    if len(payload) != len(blob) - prefix or not payload.startswith(b"\x55\xaa"):
        raise PayloadError("internal error: payload slice is invalid")
    info = {
        "dump_vbios": layout["dump_vbios"], "offset": offset, "prefix": prefix,
        "model_hints": layout["model_hints"], "model": layout["model_hints"].get("model"),
        "vfe": layout["vfe"], "base": layout["base"], "esize": esize, "count": layout["count"],
        "root": layout["root"], "root_off": layout["root_off"], "var": layout["var"],
        "slot": slot, "slot_off": slot_off, "link_off": link_off,
        "gpc_clock_entry": layout["gpc_clock_entry"],
        "checksum_fixed": checksum_fixed, "changed_bytes": len(changed),
        "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest(),
        "trailer_images_left_untouched": len(layout["trailer"]),
    }
    return payload, info


def write_atomic(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(".%s.tmp.%d" % (path.name, os.getpid()))
    try:
        tmp.write_bytes(data)
        os.chmod(str(tmp), 0o644)
        os.replace(str(tmp), str(path))
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def positive_offset(text):
    try:
        value = int(text, 10)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError("offset must be a positive integer (MHz-equivalent), got %r" % text)
    if value <= 0:
        raise argparse.ArgumentTypeError("offset must be a positive integer (MHz-equivalent), got %d" % value)
    if value > GPC_CURVE_OFFSET_LIMIT:
        raise argparse.ArgumentTypeError("offset +%d exceeds the reviewed limit +%d"
                                         % (value, GPC_CURVE_OFFSET_LIMIT))
    return value


def inspect_dump(blob, requested_vbios=None):
    """Inspect a dump without writing anything (used by --check-dump).

    Always returns a dict with size/sha256/vbios/PCI IDs/layout status; `ok` is
    True only when the layout is a supported V100 layout and (if requested)
    requested_vbios matches the dump's own version string.
    """
    info = {
        "size": len(blob),
        "sha256": hashlib.sha256(blob).hexdigest(),
        "vbios": None,
        "requested_vbios": (str(requested_vbios).strip().upper() if requested_vbios is not None else None),
        "vendor": None, "device": None, "npds_device": None, "trailers": None,
        "model": None, "model_hints": None, "product_string": None, "board_string": None,
        "layout_ok": False, "layout_error": None,
        "vfe": None, "base": None, "count": None, "esize": None,
        "root": None, "root_off": None, "slot": None, "slot_off": None,
        "clock_entry": None, "clock_mhz": None,
        "vbios_match": None, "error": None, "ok": False,
    }
    # Best-effort PCI/version/model detection even if the full layout is unsupported.
    device = None
    try:
        images = scan_images(blob)
        legacies = [im for im in images
                    if im["kind"] == "pcir" and im["vendor"] == 0x10DE and im["type"] == 0x00]
        if len(legacies) == 1:
            leg = legacies[0]
            info["vendor"] = leg["vendor"]
            info["device"] = leg["device"]
            device = leg["device"]
            for im in images:
                if im["kind"] == "npds" and im["type"] == 0xE0 and im["vendor"] == 0x10DE:
                    info["npds_device"] = im["device"]
                    break
            info["trailers"] = sum(1 for im in images if im["kind"] == "npds" and im["type"] == 0x70)
            hits = VERSION_RE.findall(blob[leg["start"]:leg["end"]])
            versions = sorted(set(h.decode("ascii").upper() for h in hits))
            if len(versions) == 1:
                info["vbios"] = versions[0]
    except PayloadError:
        pass
    if info["vbios"] is None:
        hits = VERSION_RE.findall(blob)
        versions = sorted(set(h.decode("ascii").upper() for h in hits))
        if len(versions) == 1:
            info["vbios"] = versions[0]
    hints = detect_model_hints(blob, device)
    info["model_hints"] = hints
    info["model"] = hints.get("model")
    info["product_string"] = hints.get("product_string")
    info["board_string"] = hints.get("board_string")
    try:
        layout = analyze_dump(blob, None)
    except PayloadError as err:
        info["layout_error"] = str(err)
        info["error"] = str(err)
        return info
    info["layout_ok"] = True
    info["vbios"] = layout["dump_vbios"]
    info["vendor"] = layout["legacy"]["vendor"]
    info["device"] = layout["legacy"]["device"]
    info["npds_device"] = layout["data"][0]["device"]
    info["trailers"] = len(layout["trailer"])
    info["model_hints"] = layout["model_hints"]
    info["model"] = layout["model_hints"].get("model")
    info["product_string"] = layout["model_hints"].get("product_string")
    info["board_string"] = layout["model_hints"].get("board_string")
    info["vfe"] = layout["vfe"]
    info["base"] = layout["base"]
    info["count"] = layout["count"]
    info["esize"] = layout["esize"]
    info["root"] = layout["root"]
    info["root_off"] = layout["root_off"]
    info["slot"] = layout["slot"]
    info["slot_off"] = layout["slot_off"]
    info["clock_entry"] = layout["gpc_clock_entry"]["index"]
    info["clock_mhz"] = layout["gpc_clock_entry"]["mhz"]
    if info["requested_vbios"] is not None:
        info["vbios_match"] = (info["requested_vbios"] == info["vbios"])
        if not info["vbios_match"]:
            info["error"] = ("dump vBIOS %s does not match --vbios %s; refusing to validate for the "
                             "wrong firmware" % (info["vbios"], requested_vbios))
            return info
    info["ok"] = True
    return info


def print_check_dump(path, info):
    print("build_vfe_payload: check-dump: %s" % path)
    print("  size: %d bytes" % info["size"])
    print("  sha256: %s" % info["sha256"])
    print("  vBIOS version: %s%s" % (
        info["vbios"] if info["vbios"] else "UNKNOWN",
        " (matches --vbios %s)" % info["requested_vbios"] if info["vbios_match"] else
        (" (does NOT match --vbios %s)" % info["requested_vbios"] if info["requested_vbios"] else "")))
    if info["vendor"] is not None:
        print("  PCI IDs: vendor=0x%04x device=0x%04x%s%s" % (
            info["vendor"], info["device"],
            "; NPDS chip=0x%04x" % info["npds_device"] if info["npds_device"] is not None else "",
            "; trailer images=%d" % info["trailers"] if info["trailers"] is not None else ""))
    else:
        print("  PCI IDs: unavailable (no unique NVIDIA legacy PCI image found)")
    if info.get("model_hints") is not None:
        print("  model: %s" % describe_model_hint(info["model_hints"]))
    if info.get("model") == "V100S":
        print("  V100S note: same Volta GV100 VFE mechanism, but V100S is UNTESTED on the UnderVolta")
        print("             reference rig (no V100S reference payload hashes exist). Use your own dump;")
        print("             verify + stress/calibrate before trusting any generated payload.")
    if info["layout_ok"]:
        print("  VFE table: offset=0x%x base=0x%x entries=%d slot_size=%d"
              % (info["vfe"], info["base"], info["count"], info["esize"]))
        print("  GPC curve: root equation %d at 0x%x, first free slot %d at 0x%x"
              % (info["root"], info["root_off"], info["slot"], info["slot_off"]))
        print("  GPC clock entry: %d (%d MHz) names root %d"
              % (info["clock_entry"], info["clock_mhz"], info["root"]))
        model_name = info.get("model") or "V100/V100S"
        print("  layout: SUPPORTED Tesla %s VFE layout (offsets 1..%d can be generated from this dump)"
              % (model_name, GPC_CURVE_OFFSET_LIMIT))
    else:
        print("  layout: UNSUPPORTED: %s" % info["layout_error"])
    if info["ok"]:
        print("PASS: dump is supported and ready for --dump/--vbios/--offset/--output (or 'bee-undervolt calibrate')")
    else:
        print("FAIL: %s" % info["error"])
    return 0 if info["ok"] else 2


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Build a RAM-only V100 VFE undervolt payload (vbios= registry key) from YOUR OWN vBIOS dump.",
        epilog="Examples:\n"
               "  python3 tools/build_vfe_payload.py --check-dump my_gpu.rom [--vbios 88.00.4F.00.04]\n"
               "  python3 tools/build_vfe_payload.py --dump my_gpu.rom --vbios 88.00.4F.00.04 "
               "--offset 100 --output gpu_vfe_plus100.bin",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check-dump", metavar="FILE", default=None,
                    help="inspect a dump without writing a payload; prints vBIOS/PCI IDs/size/SHA-256/support and PASS/FAIL; exit 0/2")
    ap.add_argument("--dump", default=None, help="user's own full V100 VBIOS dump (nvflash --save, nvidia-smi --gpu-rom-dump, or PCI rom sysfs file)")
    ap.add_argument("--offset", default=None, type=positive_offset,
                    help="positive VFE GPC curve offset in MHz-equivalent (reviewed range 1..500; default floor +100, max tested +300)")
    ap.add_argument("--output", default=None, help="output payload path (RAM-only vbios= buffer, never flashed)")
    ap.add_argument("--vbios", default=None, help="expected vBIOS version (e.g. 88.00.4F.00.04); dump must match or tool exits nonzero")
    args = ap.parse_args(argv)

    if args.check_dump:
        if args.dump or args.offset is not None or args.output:
            print("build_vfe_payload: error: --check-dump does not write a payload; "
                  "do not combine it with --dump/--offset/--output", file=sys.stderr)
            return 2
        dump = Path(args.check_dump)
        try:
            if not dump.is_file():
                raise PayloadError("dump file not found: %s" % dump)
            blob = dump.read_bytes()
            info = inspect_dump(blob, args.vbios)
        except PayloadError as err:
            print("build_vfe_payload: error: %s" % err, file=sys.stderr)
            return 2
        except OSError as err:
            print("build_vfe_payload: error: %s" % err, file=sys.stderr)
            return 2
        return print_check_dump(dump, info)

    if not args.dump or args.offset is None or not args.output:
        print("build_vfe_payload: error: --dump, --offset and --output are required "
              "(or use --check-dump FILE to inspect a dump)", file=sys.stderr)
        return 2
    dump = Path(args.dump)
    out_path = Path(args.output)
    try:
        if not dump.is_file():
            raise PayloadError("dump file not found: %s" % dump)
        if out_path.resolve() == dump.resolve():
            raise PayloadError("--output must not overwrite the input dump")
        blob = dump.read_bytes()
        payload, info = build_payload(blob, args.offset, args.vbios)
    except PayloadError as err:
        print("build_vfe_payload: error: %s" % err, file=sys.stderr)
        return 2
    except OSError as err:
        print("build_vfe_payload: error: %s" % err, file=sys.stderr)
        return 2
    try:
        write_atomic(out_path, payload)
    except OSError as err:
        print("build_vfe_payload: error: cannot write %s: %s" % (out_path, err), file=sys.stderr)
        return 2

    gc = info["gpc_clock_entry"]
    print("build_vfe_payload: dump %s (%d bytes) vBIOS %s" % (dump, len(blob), info["dump_vbios"]))
    print("  model: %s" % describe_model_hint(info["model_hints"]))
    if info.get("model") == "V100S":
        print("  note: Tesla V100S is supported structurally but UNTESTED on the UnderVolta reference rig;")
        print("        validate with verify + stress/calibrate before trusting this payload.")
    print("  VFE table: offset=0x%x base=0x%x entries=%d slot_size=%d" % (info["vfe"], info["base"], info["count"], info["esize"]))
    print("  GPC curve: root equation %d at 0x%x (var %d), first free slot %d at 0x%x"
          % (info["root"], info["root_off"], info["var"], info["slot"], info["slot_off"]))
    print("  GPC clock entry: %d at 0x%x (%d MHz) names root %d"
          % (gc["index"], gc["offset"], gc["mhz"], info["root"]))
    print("  set VFE curve offset: +%d MHz-equivalent (slot %d linked from root %d)"
          % (info["offset"], info["slot"], info["root"]))
    if info["checksum_fixed"]:
        for s, e, old, new in info["checksum_fixed"]:
            print("  checksum fixed: image [0x%x:0x%x] 0x%02x -> 0x%02x" % (s, e, old, new))
    else:
        print("  checksum fixed: primary images were unchanged")
    if info["trailer_images_left_untouched"]:
        print("  trailing type 0x70 trailer images left untouched: %d" % info["trailer_images_left_untouched"])
    print("  payload written: %s (%d bytes, sha256 %s)" % (out_path, info["size"], info["sha256"]))
    print("  NOTE: RAM-only vbios= payload for YOUR dump/vBIOS only. Never flash it. GPU numbering says")
    print("        nothing about silicon: the default floor is uniform +100 for every card, and matching")
    print("        a vBIOS version does NOT guarantee the same safe offset on another GPU. Prefer")
    print("        'sudo bee-undervolt calibrate' (quick probes + final soak) or verify + stress, and")
    print("        keep the guard active.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
