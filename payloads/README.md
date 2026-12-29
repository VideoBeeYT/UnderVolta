# Payloads

These are **RAM-only vBIOS override payloads** for the `vbios=` registry key
(format: raw bytes starting at VBIOS ROM offset `0x0A00`, i.e. the NVGIO/ROM
header is stripped). They are **never** written to the physical SPI flash.

> **Firmware- and board-specific.** Only use a payload on a card whose vBIOS
> version matches the table below. A payload built for another vBIOS can brick
> acceleration or hang a card until reboot. When in doubt, back up your own
> vBIOS/inforom and generate payloads for your own firmware.

| File | Target | vBIOS version | Payload bytes | SHA-256 |
| --- | --- | --- | ---: | --- |
| `gpu0_vfe_plus200.bin` | GPU0 (reference rig `0000:02:00.0`) | `88.00.8D.00.08` | 339,968 | `ecde395525fd5ec3205f0f239304bdb4b238265ba6599db4c91f9443f5a11f95` |
| `gpu0_vfe_plus300.bin` | GPU0 (reference rig `0000:02:00.0`) | `88.00.8D.00.08` | 339,968 | `f888b979a360a09a1cf593c69066a25cd17cca7784022275ff053f58dfadf8c8` |
| `gpu1_vfe_plus300.bin` | GPU1 (reference rig `0000:03:00.0`) | `88.00.4F.00.04` | 327,680 | `259b65ec9ddee3f833b5ae9c950706a82930df12540e2d075657fcc0bef0e2b0` |

`+200` / `+300` are VFE GPC curve offsets in MHz-equivalent (positive = curve
up = lower voltage at the same clock). The reference boot service uses
GPU0 `+200` and GPU1 `+300`; GPU0 `+300` was also validated clean.

## What the payloads change

Only Image3 NPDS VFE equation data is edited:

- GPU0: VFE at ROM payload offset `0x33876`, base `0x339F4`, GPC curve root 9, free slot 42.
- GPU1: VFE at ROM payload offset `0x3200E`, base `0x3218C`, GPC curve root 9, free slot 42.

Every PCI/NPDS image additive checksum is fixed so the image sums to 0 mod 256.
Payload length includes the 4 KiB VBIOS header strip: `rom[0x0A00:0x0A00+len]`.

## Generating your own

Use the upstream VFE tools (see repository README credits) to derive the VFE
base and GPC curve root from **your own** VBIOS dump, append the constant-MHz
equation, fix checksums, and then validate with the `scripts/stress/` tools.
Do not copy these offsets to a different vBIOS version.
