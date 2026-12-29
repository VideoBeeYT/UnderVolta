# Payloads and local payload generation

**No modified NVIDIA firmware is shipped in this repository.** There are no
`.bin` payload files here. Payloads are built locally from **your own card's
vBIOS dump** and loaded only into the NVIDIA driver's RAM registry (`vbios=`);
they are **never** written to the physical SPI flash.

## How payloads are handled (fail closed)

- `payloads/manifest.tsv` contains metadata and SHA-256 hashes for our two
  reference test boards' tested payloads only. The binaries are **not**
  included and cannot be reconstructed from the manifest.
- Each card's PCI BDF and vBIOS version are auto-detected, and each card is
  handled independently using one of:
  1. a full vBIOS dump passed with `--gpu0-dump FILE` / `--gpu1-dump FILE`;
  2. an auto-detected dump at `/etc/v100/gpu0_vbios_backup.rom` /
     `/etc/v100/gpu1_vbios_backup.rom`; or
  3. an explicit payload built from that card's own dump and passed with
     `--gpu0-payload FILE` / `--gpu1-payload FILE` (GPU0/GPU1 flags; copied
     as-is).
- The installer/CLI runs the local generator for dump inputs:

```bash
python3 tools/build_vfe_payload.py \
  --dump /path/to/your_gpu_vbios_backup.rom \
  --vbios 88.00.8D.00.08 \
  --offset 20 \
  --output /path/to/gpu0_plus20.bin
```

`--vbios` must equal that card's `nvidia-smi --query-gpu=vbios_version`;
the tool exits nonzero if the dump's own vBIOS does not match. The output is
the RAM payload `full_rom[0x0A00:]` with the VFE curve offset applied and
checksums repaired.
- **Unknown vBIOS, mismatched dump vBIOS, or missing payload/dump fails
  closed**: nothing is guessed, nothing is installed/changed, and no other
  firmware's payload is ever reused.
- **UnderVolta does not download firmware, ship modified firmware, or invent
  VFE layouts for arbitrary unknown vBIOS versions.** For a firmware whose
  layout is not supported by the local tool, derive a payload from your own
  dump with the upstream tools (see below) and pass it explicitly.
- **Conservative offsets:** recommended starting offsets are **+20 (GPU0)** and
  **+35 (GPU1+)**. A matching vBIOS does not mean an offset is safe; cards vary
  in silicon quality. Soak-test (`verify` + `stress --hard`) before raising.
  The +200/+300 values below were validated only on our two reference cards and
  must be passed explicitly (`--gpu0-offset 200 --gpu1-offset 300`).

## Reference metadata (our test boards only, NOT shipped)

These SHA-256 values describe payloads that were built for our two test boards
during original research. They are reference metadata in `payloads/manifest.tsv`;
no payload file is provided.

| Target | vBIOS version | Tested offset | Payload bytes | Reference SHA-256 (not shipped) |
| --- | --- | ---: | ---: | --- |
| GPU0 (reference rig `0000:02:00.0`) | `88.00.8D.00.08` | +200 | 339,968 | `ecde395525fd5ec3205f0f239304bdb4b238265ba6599db4c91f9443f5a11f95` |
| GPU0 (reference rig `0000:02:00.0`) | `88.00.8D.00.08` | +300 | 339,968 | `f888b979a360a09a1cf593c69066a25cd17cca7784022275ff053f58dfadf8c8` |
| GPU1 (reference rig `0000:03:00.0`) | `88.00.4F.00.04` | +300 | 327,680 | `259b65ec9ddee3f833b5ae9c950706a82930df12540e2d075657fcc0bef0e2b0` |

`+200` / `+300` are VFE GPC curve offsets in MHz-equivalent (positive = curve
up = lower voltage at the same clock). Reference metadata rules:

- `install.sh` / `bee-undervolt autoconfig` defaults are +20 (GPU0) / +35
  (GPU1+), not +200/+300.
- `manifest.tsv` columns: `VBIOS`, `OFFSET`, `GPU_HINT`, `FILE`, `SHA256`,
  `BYTES`. It holds metadata only; missing `.bin` files are expected.
- When a locally generated payload's vBIOS+offset matches one of these rows,
  the installer compares its size/SHA-256 against the reference metadata and
  refuses on mismatch (fail closed). Offsets without a reference row rely on
  format validation, `verify` and `stress`.
- Mixed vBIOS versions across cards work when every card is covered by its own
  dump/payload.

## Payload format and what changes

Payload format: `full_rom[0x0A00:]`. The `0xA00`-byte (2,560-byte) NVGIO/ROM
prefix is stripped, so a full 342,528 B dump yields a 339,968 B payload and a
full 330,240 B dump yields a 327,680 B payload.

Only Image3 NPDS VFE equation data is edited:

- GPU0 (`88.00.8D.00.08`): VFE at payload offset `0x33876`, base `0x339F4`, GPC curve root 9, free slot 42.
- GPU1 (`88.00.4F.00.04`): VFE at payload offset `0x3200E`, base `0x3218C`, GPC curve root 9, free slot 42.

Every PCI/NPDS image additive checksum is repaired so each image sums to 0
mod 256. Image0 code is never edited. Design details: `../docs/TECHNICAL.md`.

## Generating your own with upstream tools

If the local generator does not support a firmware's VFE layout, use the
upstream research/editor tools to derive the VFE base and GPC curve root from
**your own** full vBIOS dump, append the constant-MHz equation, fix checksums,
and validate with `scripts/stress/` or `bee-undervolt verify` /
`stress --hard`:

- `xmm2333/Tesla-v100-vbios-research`
- `scvxzf1/v100-vbios-research`
- `Panchovix/nvidia-vbios-vix-editor`

Do not copy these offsets or payloads to a different vBIOS version; UnderVolta
will refuse them and will not generate a payload for you.
