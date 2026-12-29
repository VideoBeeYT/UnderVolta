# Technical report — BeeUndervolt-V100

## 1. Test hardware

- 2× NVIDIA Tesla V100-PCIE-16GB (`sm_70`), reference BDFs `0000:02:00.0` and `0000:03:00.0`
- Reference host: Xeon E5-1650, 16 GB host RAM, Ubuntu 24.04, NVIDIA proprietary driver `580.178.04`/`580.196.07`
- VBIOS versions:
  - GPU0: `88.00.8D.00.08` (bug: board has 32 GB? No — 16 GB V100-PCIE; backup `/home/gabriels/nvflash_dl/gpu0_vbios_backup.rom`, 342,528 B full ROM dump)
  - GPU1: `88.00.4F.00.04` (16 GB; backup 330,240 B full ROM dump, inforom backup 17,292 B)
- Safety envelope: ECC on, 200 W power cap, 85% fan PWM via Fintek F71889A (`f71882fg`), stock HBM clock **877.5 MHz** (never overclock memory).

> The reference rig's two cards have different VBIOS versions and therefore need different payload bases/lengths. Always match payload to exact firmware version.

## 2. Mechanism

### 2.1 RAM-only vBIOS override

The NVIDIA Linux driver checks the adapter registry key `vbios` when initializing a GPU. Writing raw payload bytes to the per-GPU registry file:

```bash
{ printf 'vbios='; cat payload.bin; } > /proc/driver/nvidia/gpus/<BDF>/registry
```

causes the driver to use that image from host RAM. The physical flash is never touched; `rmmod nvidia` or reboot restores stock firmware. The key must be written **before** the adapters are initialized and there can only be one override per module lifetime on the global file; per-GPU injection requires per-GPU registry paths before initialization.

`nvidia-modeset`/`nvidia-drm` are blocked during injection (`/etc/modprobe.d/zz-v100-vfe-undervolt.conf` contains `install nvidia-modeset /bin/true` and `install nvidia-drm /bin/true`) because udev rules otherwise open the GPUs early. `nvidia` + `nvidia_uvm` are sufficient for compute.

Payload format: `full_rom[0x0A00:]` (strip NVGIO header: 4 KiB header; payload sizes 339,968 B and 327,680 B above).

### 2.2 VFE GPC curve edit

The Volta VFE (Voltage/Frequency Engine) PERF table is a graph of equations. The GPC clock root node outputs the requested SM frequency; `nvidia-vbios-vix-editor` (Panchovix) and `xmm2333`'s research tools expose the VFE layout:

- VFE tables are referenced from the BIT `P+0x20` pointer.
- The GPC root equation node is identified by the clock-programming table GPC row (`C+0x0C`); root index in our payloads is **9**.
- A VFE equation node has a fixed byte encoding; a constant-MHz equation (`vfe_constant_mhz`) appended in the first free slot and linked from the root via its `next` byte shifts the entire curve by `offset` MHz.
- **Positive offset shifts the curve up = higher clock at the same voltage = undervolt at fixed clock.** Negative offset would request more voltage.

Offsets derived for our boards:

| Board | VFE payload offset | VFE base | GPC root | Free slot |
| --- | ---: | ---: | ---: | ---: |
| GPU0 (`88.00.8D.00.08`) | `0x33876` | `0x339F4` | 9 | 42 |
| GPU1 (`88.00.4F.00.04`) | `0x3200E` | `0x3218C` | 9 | 42 |

After editing, every additive checksum of every PCI/NPDS image must be repaired so each image sums to 0 mod 256. Image0 code must not be edited (signature/rejection); only Image3 NPDS data equations are changed.

## 3. Ladder results

Stress tool: `scripts/stress/stress_clock.py` with `scripts/stress/hard_stress` (custom CUDA TC + FFMA kernel, 8 s per run, 29 samples). Full logs are in `results/`.

| Offset | GPU0 power | GPU1 power | Notes |
| ---: | ---: | ---: | --- |
| stock | 113 W | 114 W | baseline |
| +50 | — | 109 W | |
| +75 | — | 107 W | |
| +100 | — | 105 W | |
| +125 | — | 103 W | |
| +150 | — | 102 W | |
| +175 | — | 98 W | |
| +200 | 94 W | 97 W | deployed GPU0 default |
| +250 | — | 92 W | |
| +300 | **88 W** | **91–92 W** | deployed GPU1 default; GPU0 +300 validated clean |
| +400 | 87 W | ~92 W | voltage floor, no useful gain |
| +500 | 87 W | ~92 W | backed off |

SM clocks stayed at 1380 MHz (max reported 1380 MHz) during all runs; temps 33–38 °C with 85% fans; ECC and retired pages unchanged.

### Correctness and stability gates

- FFMA result hash stock vs undervolt: `5ba3c6512d4c5886` (identical)
- MMA result hash stock vs undervolt: `d97072205727570d` (identical)
- 60 s `hard_stress` soak with tensor + FFMA loads clean
- ECC corrected/uncorrected 0/0, retired pages 0/0, no Xid events during validation
- Backed off from +500 to +300/+200 for margin: undervolt failure modes can be **silent wrong results**, not just crashes, so the boot default is intentionally one step below the voltage floor on GPU0.

> Board-to-board variation is expected. Do not assume another V100 will tolerate the same offset; repeat the Ladder + hash check on your own card.

## 4. Boot-time injection service

Unit order (see `scripts/v100-vfe-undervolt.service`): `DefaultDependencies=no`, after `systemd-udevd`/`local-fs`, **before** `v100-dual-protection`, `v100-dual-health`, `nvidia-persistenced`, `v100-deadman.timer`.

`scripts/v100-vfe-undervolt.sh`:

1. Asserts payload files exist.
2. Creates the `modprobe.d` blocks for `nvidia-modeset`/`nvidia-drm` if missing.
3. Unloads `nvidia_drm nvidia_modeset nvidia_uvm nvidia`.
4. `modprobe nvidia`, waits for `/proc/driver/nvidia/gpus/<BDF>/registry` for both cards.
5. Writes each payload to its per-GPU registry (`vbios=`).
6. Calls `nvidia-smi -L` to force adapter initialization with the overrides.
7. Logs result to `/var/log/v100-vfe-undervolt.log`.

Current service points `PAY0=/etc/v100/gpu0_vfe_plus200.bin`, `PAY1=/etc/v100/gpu1_vfe_plus300.bin`. Edit paths/BDFs for your rig.

## 5. Guard, deadman and fail-safe details

`scripts/v100-guard.py` is the reference ECC/thermal/Xid guard. In default
ALERT-ONLY mode it:

- polls temperature, power and Xid events; uses a 100 ms fast ECC/retired-page watcher subprocess;
- on first new corrected/uncorrected ECC, retired/pending page, or ECC-mode change:
  - latches `/run/v100-guard/emergency.lock`;
  - kills GPU compute processes and stops inference units;
  - sets both GPUs to 100 W and full fans;
  - snapshots diagnostics to `/var/log/v100-emergency-<timestamp>.log`;
  - stays alive (does not power off).
- **Emergency lock must be cleared manually** and power limits restored (200 W) before re-arming.

Independent `scripts/v100-deadman.py` is run by `v100-deadman.timer`; if the guard's armed heartbeat is stale >60 s, it invokes the guard's emergency path. **Important operational note:** if you stop `v100-dual-health` manually for benchmarking, also stop `v100-deadman.timer`, or the deadman will trip the emergency path and latch the 100 W caps. We learned this the hard way during benchmarking; the fix is to manage both units together.

PCIe BAR1 P2P preconditions can be rejected on virtualized/IOMMU hosts (`BAR1 unassigned or malformed`); the driver then falls back to mapped host memory. This is unrelated to undervolt.

## 6. Validation checklist for a new card

1. Back up full vBIOS and inforom before any write; record `sha256sum`.
2. Record stock `nvidia-smi -q -d CLOCK,ECC,PAGE_RETIREMENT` and stock stress power.
3. Derive payload for your exact VBIOS version (do not reuse ours blindly).
4. Inject +20/+35/+50 first; verify clock stays at max and compute hashes match stock.
5. Step upward; after each step run:
   - `verify_kernel` FFMA hash and `verify_mma` MMA hash vs stock
   - `stress_clock.py` 8 s power/clocks/temperature
   - ECC/retired counters + Xid check
   - ≥10 min full-load soak before keeping the setting.
6. Back off one step from any anomaly; keep 200 W cap + fans + ECC guard enabled.

## 7. Revert

```bash
sudo systemctl disable v100-vfe-undervolt.service
sudo reboot
# or, without reboot, unload/reload the NVIDIA modules after disabling the unit
```

Because injection is RAM-only, a reboot or module reload always returns to stock firmware. Physical SPI flash is never modified by this repository.

## 8. One-command installer, autoconfig and CLI

`install.sh` is the supported turnkey path. It:

- verifies root/GPU/empty-compute state;
- installs payloads, scripts, systemd units and `/usr/local/sbin/bee-undervolt`;
- compiles `scripts/stress/bee_gpu_stress.cu` to `/usr/local/libexec/bee-undervolt/bee_gpu_stress`;
- runs `bee-undervolt autoconfig`, which detects GPUs/BDFs/vBIOS and matches each GPU against `payloads/manifest.tsv` for the requested offset (default GPU0 `+200`, GPU1+ `+300`), verifies payload SHA256, copies to `/etc/v100/`, and writes `/etc/v100/undervolt.conf`;
- enables `v100-vfe-undervolt.service`, `v100-dual-protection.service`, `v100-dual-health.service`, `v100-deadman.timer`;
- saves deterministic stock hashes (`verify --save-stock`), applies the RAM override (`bee-undervolt apply`), verifies stock vs undervolt hashes, then runs `stress --hard`;
- disables the boot undervolt automatically if verification or stress fails.

`/etc/v100/undervolt.conf` is sourced by the injector and parsed by the guard and CLI. Example keys: `GPU0_BDF`, `GPU0_PAYLOAD`, `GPU1_BDF`, `GPU1_PAYLOAD`, `POWER_CAP_W=200`, `POWER_SAFE_W=100`, `ECC_ENFORCE=1`, `SM_CLOCK_LOCK=1380,1380`, `FAN_PATH=auto`, `FAN_PWM=217`, temperature thresholds, `GPU_NAME_MATCH=V100`, `GPU_COUNT=0` (0=any matching count), `STOP_UNITS=...`. Up to four GPU slots are supported by the injector.

The guard now auto-detects matching GPUs (no hardcoded UUIDs/binary) and the Fintek fan path (`/sys/devices/platform/f71882fg.*`); it reads all thresholds from the config. `v100-deadman.py` checks `systemctl is-active v100-dual-health.service` before firing, so deliberately stopping the guard for maintenance/benchmarking cannot latch the 100 W emergency cap; stop `v100-deadman.timer` and `v100-dual-health.service` together anyway.

CLI commands:

```bash
bee-undervolt status
bee-undervolt verify [--save-stock]
bee-undervolt stress [--seconds 60] [--hard] [--mem-mb 2048] [--allow-busy]
bee-undervolt apply [--force]
bee-undervolt autoconfig [--gpu0-offset N] [--gpu1-offset M] [--gpu0-payload FILE] ...
bee-undervolt emergency-clear
bee-undervolt uninstall --yes
```

`autoconfig` refuses unmatched vBIOS versions and SHA256 mismatches; explicit payload paths are available for boards whose vBIOS is not in the manifest.

## 9. Harder stress and deterministic verification

`scripts/stress/bee_gpu_stress.cu` (compiled with `nvcc -O3 -arch=sm_70`) contains:

- a fused Tensor Core `mma.m8n8k4` + FP32 FFMA + FP64 + integer ALU kernel with deterministic per-thread outputs;
- a full-buffer HBM pattern fill/verify kernel (`uint4` streaming, pattern derived from index/pass/seed) reporting mismatches through an atomic error counter and per-thread hashes;
- `--mode verify`: fixed iterations and two memory passes; prints `BEE_STRESS_JSON` with `tc_hash`, `fp64_hash`, `mem_hash`, `mem_errors`. The installer records this as `stock_hashes.json` before applying the undervolt and compares after: a mismatch proves silent wrong results (use it as a hard fail).
- `--mode stress --workload mix|tc|mem`: `mix` runs TC/ALU/FP64 and HBM fill/verify concurrently on separate streams until the timer ends; `tc` runs the compute kernel only (max voltage droop); `mem` runs HBM integrity loops only (max memory stress, designed to catch marginal/recovered HBM pages).
- `bee-undervolt stress --hard --seconds S` runs six alternating phases (`mix`, `tc`, `mem`, `mix`, `tc`, `mem`) over `S` seconds (default HBM buffer 2 GiB), monitors ECC/retired pages/Xid/temperature/clocks/power every 0.5 s, records max temp/power/min SM clock, checks every phase's JSON for memory errors, and runs a final deterministic hash verify. Any fault or mismatch returns nonzero.

Older single-purpose kernels (`verify_kernel.cu`, `verify_mma.cu`, `hard_stress.cu`, `stress_clock.py`, `ecc_guard.py`, `ecc_stress.py`) remain in `scripts/stress/` for reference and ladder reproduction.
