# Payloads

These are **RAM-only vBIOS override payloads** for the per-GPU NVIDIA driver
registry key (`vbios=`). They are **never** written to the physical SPI flash.
Each payload is the raw slice `full_rom[0x0A00:]`: the `0xA00`-byte (2,560-byte)
NVGIO/ROM prefix is stripped, so GPU0 is `342,528 - 2,560 = 339,968 B` and GPU1
is `330,240 - 2,560 = 327,680 B`.

> **Firmware- and board-specific.** Only use a payload on a card whose vBIOS
> version matches the table below. A payload built for another vBIOS can hang a
> card or corrupt compute results until reboot. When in doubt, back up your own
> vBIOS/inforom and generate payloads for your own firmware.

## How matching works (and unknown vBIOS versions)

- `install.sh` / `bee-undervolt autoconfig` auto-detects **each card's** PCI BDF
  and vBIOS version, then matches **every card independently** against
  `manifest.tsv` for its exact vBIOS version + requested offset (GPU0 uses
  `--gpu0-offset`, GPU1+ uses `--gpu1-offset`), verifying size and SHA-256.
- Mixed/different vBIOS versions across cards are supported only when every
  card is covered: each card needs a matching manifest payload, or GPU0/GPU1
  can use an explicit payload (`--gpu0-payload` / `--gpu1-payload`). Explicit
  payloads are copied as-is and are not hash-checked against the manifest.
- **Unknown vBIOS versions are refused safely.** No offset is guessed, no other
  firmware's payload is reused, and the existing config is left unchanged.
- **No auto-generation.** UnderVolta does not create or patch a VFE payload for
  an arbitrary unknown vBIOS. You must dump your own vBIOS and generate a
  payload with the upstream tools (see "Generating your own" below).

| File | Target | vBIOS version | Payload bytes | SHA-256 |
| --- | --- | --- | ---: | --- |
| `gpu0_vfe_plus200.bin` | GPU0 (reference rig `0000:02:00.0`) | `88.00.8D.00.08` | 339,968 | `ecde395525fd5ec3205f0f239304bdb4b238265ba6599db4c91f9443f5a11f95` |
| `gpu0_vfe_plus300.bin` | GPU0 (reference rig `0000:02:00.0`) | `88.00.8D.00.08` | 339,968 | `f888b979a360a09a1cf593c69066a25cd17cca7784022275ff053f58dfadf8c8` |
| `gpu1_vfe_plus300.bin` | GPU1 (reference rig `0000:03:00.0`) | `88.00.4F.00.04` | 327,680 | `259b65ec9ddee3f833b5ae9c950706a82930df12540e2d075657fcc0bef0e2b0` |

`+200` / `+300` are VFE GPC curve offsets in MHz-equivalent (positive = curve
up = lower voltage at the same clock). The default installer offsets are GPU0
`+200` and GPU1+ `+300`; GPU0 `+300` was also validated clean.

`manifest.tsv` is the machine-readable map (`VBIOS`, `OFFSET`, `GPU_HINT`, file,
SHA-256, bytes) used by `install.sh` / `bee-undervolt autoconfig`. It verifies
size and SHA-256 before copying a matched payload to `/etc/v100/`. Own payloads
passed with `--gpu0-payload` / `--gpu1-payload` (GPU0/GPU1 only) are copied
as-is and are not checked against this manifest, so confirm they were built for
the exact vBIOS on the card.

## What the payloads change

Only Image3 NPDS VFE equation data is edited:

- GPU0: VFE at payload offset `0x33876`, base `0x339F4`, GPC curve root 9, free slot 42.
- GPU1: VFE at payload offset `0x3200E`, base `0x3218C`, GPC curve root 9, free slot 42.

Every PCI/NPDS image additive checksum is repaired so each image sums to 0
mod 256. Image0 code is never edited. Design details: `../docs/TECHNICAL.md`.

## Generating your own

Use the upstream VFE tools (see the repository README credits:
`xmm2333/Tesla-v100-vbios-research`, `scvxzf1/v100-vbios-research`,
`Panchovix/nvidia-vbios-vix-editor`) to derive the VFE base and GPC curve root
from **your own** vBIOS dump, append the constant-MHz equation, fix checksums,
and validate with the `scripts/stress/` tools or the installed
`bee-undervolt verify` / `stress --hard` commands. Do not copy these offsets or
payloads to a different vBIOS version; UnderVolta will not generate one for you.
