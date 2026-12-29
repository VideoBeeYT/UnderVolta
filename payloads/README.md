# Payloads and local payload generation

**No modified NVIDIA firmware is shipped in this repository.** There are no
`.bin` payload files in the current tree. Payloads are built locally from **your
own card's vBIOS dump** and loaded only into the NVIDIA driver's RAM registry
(`vbios=`); they are **never** written to the physical SPI flash.

## Supported cards: V100 and V100S

- **Tesla V100 (all form factors)** and **Tesla V100S PCIe 32GB** are supported;
  both are Volta GV100 (`sm_70`). V100: HBM 877 MHz stock, guard 200 W cap +
  SM 1380 MHz lock. V100S: 32 GB HBM2e ~1107 MHz (~1134 GB/s) stock, SM boost
  ~1597 MHz (base 1245), 250 W TDP, passive dual-slot; **never lock V100S to
  1380 MHz and never change HBM clocks**.
- **V100S is NOT in our reference manifest and we have NO V100S hardware on our
  test rig.** V100S has different vBIOS versions; there are no V100S reference
  hashes or measured V100S power-savings claims. Dump your own V100S vBIOS,
  check it with `python3 tools/build_vfe_payload.py --check-dump FILE --vbios
  VER`, and generate payloads locally (`--gpuN-dump`, explicit payloads, or
  `tools/build_vfe_payload.py`). Unknown/unsupported V100S VFE layouts fail
  closed. V100S undervolt settings are untested on our rig: uniform +100 floor
  applies, but use verify + hard stress + calibrate (300 s soak default) and
  back off on any anomaly before persisting.
- Mixed V100 + V100S systems are handled per card: each card needs its own
  vBIOS dump and gets its own payload/offset; the guard applies per-card model
  policy (V100 200 W / SM 1380 lock; V100S 250 W / SM lock skipped) while
  thermal/ECC/fan/emergency protections are shared. Reference manifest rows
  below cover only our two V100 cards.

## Repository history note (honest disclosure)

Firmware payload binaries were removed from the current history via rewrite.
Old unlinked commits may stay cached/accessible by commit SHA on GitHub for a
while; they can remain reachable until GitHub Support purges them (or the
repository is recreated). No payload binaries exist in current HEAD.

## How payloads are handled (fail closed)

- `payloads/manifest.tsv` contains metadata and SHA-256 hashes for our two
  reference test boards' tested payloads only. The binaries are **not**
  included and cannot be reconstructed from the manifest.
- Each card's PCI BDF, model (V100 vs V100S), and vBIOS version are
  auto-detected, and each card is handled independently using one of:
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
- **Uniform default offset +100 for every GPU.** GPU index says nothing about
  silicon quality; every card starts at the same +100 floor. A matching vBIOS
  does not mean an offset is safe; cards vary in silicon quality. Use the
  smart calibration flow (`install.sh --calibrate` / `bee-undervolt calibrate`:
  15 s screening probes, plateau/fault stop, 50 safety backoff (one full +50 step) on every stop, decisive final soak
  default 300 s) to find a safe offset faster, or soak-test (`verify` +
  `stress --hard --seconds 300`) before raising. A 300 s soak at our old +300
  setting failed on GPU1 after ~94 s (Xid 172/48/13); GPU0 did not fail and
  stayed at +200. Test rig now runs (and persisted) per-card GPU0 +200 /
  GPU1 +200; a fresh 300 s soak at that setting passed (0 ECC/Xid/memory errors,
  hashes identical, max_temp 65.0 C, max_power 191.9 W, min_sm 645 MHz
  transient under 65 C warm-tier 130 W cap restored after ~120 s).
  The +200/+300 values below were validated only on our two reference cards and
  must be passed explicitly (`--gpu0-offset 200 --gpu1-offset 200`; +300 on GPU1 failed a 300 s soak and is not recommended).

## Reference metadata (our two V100 test boards only, NOT shipped; no V100S rows)

These SHA-256 values describe payloads that were built for our two test boards
during original research. They are reference metadata in `payloads/manifest.tsv`;
no payload file is provided.

| Target | vBIOS version | Tested offset | Payload bytes | Reference SHA-256 (not shipped) |
| --- | --- | ---: | ---: | --- |
| GPU0 (reference rig `0000:02:00.0`) | `88.00.8D.00.08` | +100 | 339,968 | `0e85df69ffbe1a830e09b823bd4c5e367335899e2988e30d95efe18019eab85a` |
| GPU1 (reference rig `0000:03:00.0`) | `88.00.4F.00.04` | +100 | 327,680 | `e6cbc1438cc42c06fc084406b79171635b55c0218bdc08d2be8bdc87638efdb9` |
| GPU0 (reference rig `0000:02:00.0`) | `88.00.8D.00.08` | +200 | 339,968 | `ecde395525fd5ec3205f0f239304bdb4b238265ba6599db4c91f9443f5a11f95` |
| GPU0 (reference rig `0000:02:00.0`) | `88.00.8D.00.08` | +300 | 339,968 | `f888b979a360a09a1cf593c69066a25cd17cca7784022275ff053f58dfadf8c8` |
| GPU1 (reference rig `0000:03:00.0`) | `88.00.4F.00.04` | +300 | 327,680 | `259b65ec9ddee3f833b5ae9c950706a82930df12540e2d075657fcc0bef0e2b0` |

`+200` / `+300` are VFE GPC curve offsets in MHz-equivalent (positive = curve
up = lower voltage at the same clock). Reference metadata rules:

- `install.sh` / `bee-undervolt autoconfig` default offset is the uniform
  **+100** for every GPU (V100 and V100S), not +200/+300. Offsets are per card;
  test-rig note: GPU1 failed a 300 s soak at +300 while GPU0 stayed at +200;
  the rig now runs GPU0 +200 / GPU1 +200.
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

## How to dump your card's vBIOS (read-only)

Dump each card's **own** full vBIOS. Never flash/write the ROM; these steps
only read it.

### Option A: NVFlash (TechPowerUp, read-only save)

```bash
# Verify indices/cards first (read-only); use the index shown by NVFlash.
sudo nvflash --list
sudo nvflash -i 0 --save /etc/v100/gpu0_vbios_backup.rom
sudo nvflash -i 1 --save /etc/v100/gpu1_vbios_backup.rom
```

Use only the read-only `--save` option (with `-i <index>` for multi-GPU). Never
use NVFlash write/flash commands.

### Option B: Linux sysfs PCI ROM (no extra tools)

```bash
BDF=0000:02:00.0   # from: nvidia-smi --query-gpu=index,pci.bus_id,vbios_version
echo 1 | sudo tee /sys/bus/pci/devices/$BDF/rom
sudo dd if=/sys/bus/pci/devices/$BDF/rom of=/etc/v100/gpu0_vbios_backup.rom bs=1M status=progress
echo 0 | sudo tee /sys/bus/pci/devices/$BDF/rom
```

Repeat per GPU (GPU1 is usually `0000:03:00.0`; always use the BDF reported by
`nvidia-smi`). The `rom` file is read-only until enabled and returns to
write-protected after `echo 0`; if the kernel/driver exposes no readable ROM
(`dd` permission/size error), use NVFlash instead.

### Confirm the dump

```bash
nvidia-smi --query-gpu=index,pci.bus_id,vbios_version --format=csv
ls -l /etc/v100/gpu*_vbios_backup.rom   # reference PCIe 16GB full sizes: 330,240 / 342,528 B
sha256sum /etc/v100/gpu*_vbios_backup.rom
python3 tools/build_vfe_payload.py --check-dump /etc/v100/gpu0_vbios_backup.rom --vbios 88.00.8D.00.08
```

`--check-dump` verifies the dump is a supported V100 image and that its vBIOS
version matches `nvidia-smi`; it writes no payload. Expected full-dump sizes on
our reference V100-PCIE-16GB cards are about 330,240 B and 342,528 B (other
V100 models may differ; a tiny 64 KiB sysfs read is usually a truncated/failed
dump, not a full ROM). Record `sha256sum` for your backups.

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
