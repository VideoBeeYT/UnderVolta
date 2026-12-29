# Technical report - UnderVolta

## 1. Test hardware

- 2x NVIDIA Tesla V100-PCIE-16GB (`sm_70`), reference BDFs `0000:02:00.0` and `0000:03:00.0`
- Reference host: Xeon E5-1650, 16 GB host RAM, Ubuntu 24.04, NVIDIA proprietary driver `580.178.04` / `580.196.07` (used during the original research and validation)
- VBIOS and payload sizes:
  - GPU0: vBIOS `88.00.8D.00.08` (16 GB V100-PCIE; full ROM dump 342,528 B, payload 339,968 B)
  - GPU1: vBIOS `88.00.4F.00.04` (16 GB V100-PCIE; full ROM dump 330,240 B, payload 327,680 B, inforom backup 17,292 B)
- Safety envelope: ECC on, 200 W power cap, 85% fan PWM via Fintek F71889A (`f71882fg`), stock HBM clock **877.5 MHz** (never overclock memory).

> The reference rig's two cards have different vBIOS versions and therefore need different payload bases and lengths. Always match the payload to the exact firmware version.

## 2. Mechanism

### 2.1 RAM-only vBIOS override

The NVIDIA Linux driver checks the adapter registry key `vbios` when initializing a GPU. Writing raw payload bytes to the per-GPU registry file:

```bash
{ printf 'vbios='; cat payload.bin; } > /proc/driver/nvidia/gpus/<BDF>/registry
```

makes the driver use that image from host RAM. The physical flash is never touched; `rmmod nvidia` or a reboot restores stock firmware.

Important constraints:

- The key must be written **before** the adapters are initialized.
- The global `/proc/driver/nvidia/registry` only accepts one `vbios` override per module lifetime. Per-GPU injection uses the per-GPU registry paths before adapter initialization.
- `nvidia-modeset` and `nvidia-drm` are blocked during injection (`/etc/modprobe.d/zz-v100-vfe-undervolt.conf` contains `install nvidia-modeset /bin/true` and `install nvidia-drm /bin/true`), because udev rules otherwise open the GPUs early. `nvidia` + `nvidia_uvm` are sufficient for compute.

Payload format: `full_rom[0x0A00:]`. The `0xA00`-byte (2,560-byte) NVGIO/ROM prefix is stripped, so `342,528 - 2,560 = 339,968 B` (GPU0) and `330,240 - 2,560 = 327,680 B` (GPU1).

### 2.2 VFE GPC curve edit

The Volta VFE (Voltage/Frequency Engine) PERF table is a graph of equations. The GPC clock root node outputs the requested SM frequency. `nvidia-vbios-vix-editor` (Panchovix) and `xmm2333`'s research tools expose the VFE layout:

- VFE tables are referenced from the BIT `P+0x20` pointer.
- The GPC root equation node is identified by the clock-programming table GPC row (`C+0x0C`); the root index in our payloads is **9**.
- A VFE equation node has a fixed byte encoding. A constant-MHz equation appended in the first free slot and linked from the root via its `next` byte shifts the curve by `offset` MHz.
- **A positive offset shifts the curve up, giving a higher clock at the same voltage, which is an undervolt at fixed clock.** A negative offset would request more voltage.

Offsets derived for the reference boards:

| Board | VFE payload offset | VFE base | GPC root | Free slot |
| --- | ---: | ---: | ---: | ---: |
| GPU0 (`88.00.8D.00.08`) | `0x33876` | `0x339F4` | 9 | 42 |
| GPU1 (`88.00.4F.00.04`) | `0x3200E` | `0x3218C` | 9 | 42 |

After editing, every additive checksum of every PCI/NPDS image must be repaired so each image sums to 0 mod 256. Image0 code must not be edited (signature/rejection); only Image3 NPDS data equations are changed.

### 2.3 Payload matching and vBIOS versions

- `install.sh` / `bee-undervolt autoconfig` auto-detects **every visible card's**
  PCI BDF and vBIOS version (`nvidia-smi`), then matches **each card
  independently** against `payloads/manifest.tsv` using that card's exact vBIOS
  version and its requested offset (GPU0 uses `--gpu0-offset`, GPU1..3 use
  `--gpu1-offset`; `GPU_HINT` only prefers the matching slot for the same
  vBIOS + offset).
- A card explicitly given `--gpu0-payload` / `--gpu1-payload` uses that file
  instead of a manifest lookup (explicit payloads are available for GPU0/GPU1
  only and are copied as-is; they are not SHA-256 checked against the manifest).
  GPU2/GPU3 always use manifest lookup.
- **Mixed/different vBIOS versions across cards are supported only if every
  card is covered**: each card needs a manifest entry for its exact vBIOS +
  offset, or (GPU0/GPU1) an explicit payload. Our reference rig itself is mixed:
  `88.00.8D.00.08` on GPU0 and `88.00.4F.00.04` on GPU1.
- **Unknown vBIOS versions are refused safely.** If any card has no matching
  manifest entry (or a manifest payload fails size/SHA-256 verification),
  autoconfig exits with an error, does not guess offsets, does not reuse another
  firmware's payload, and does not modify `/etc/v100/undervolt.conf` or copy the
  planned payloads.
- **UnderVolta does not auto-generate VFE payloads** for arbitrary unknown
  vBIOS versions. The user must back up the card's own vBIOS/inforom and
  generate a payload externally with the upstream tools (see
  `payloads/README.md` and sections 2.2 and 6), then supply it explicitly.

## 3. Ladder results

This ladder is the original research data. It was measured with the legacy tools `scripts/stress/stress_clock.py` and `scripts/stress/hard_stress.cu` (8 s per run, 29 samples). Full logs are in `results/`.

| Offset | GPU0 power | GPU1 power | Notes |
| ---: | ---: | ---: | --- |
| stock | 113 W | 114 W | baseline |
| +50 | - | 109 W | |
| +75 | - | 107 W | |
| +100 | - | 105 W | |
| +125 | - | 103 W | |
| +150 | - | 102 W | |
| +175 | - | 98 W | |
| +200 | 94 W | 97 W | shipped GPU0 default |
| +250 | - | 92 W | |
| +300 | **88 W** | **91-92 W** | shipped GPU1 default; GPU0 +300 validated clean |
| +400 | 87 W | ~92 W | voltage floor, no useful gain |
| +500 | 87 W | ~92 W | backed off |

SM clocks stayed at 1380 MHz (max reported 1380 MHz) during all runs; temperatures were 33-38 C with 85% fans; ECC and retired pages were unchanged.

### Correctness and stability gates

- Legacy FFMA result hash stock vs undervolt: `5ba3c6512d4c5886` (identical)
- Legacy MMA result hash stock vs undervolt: `d97072205727570d` (identical)
- 60 s `hard_stress` soak with tensor + FFMA loads clean per card
- ECC corrected/uncorrected 0/0, retired pages 0/0, no Xid events during validation
- Backed off from +500 to +300 (and GPU0 to +200 by default) for margin: undervolt failure modes can be **silent wrong results**, not just crashes, so the boot default sits below the measured voltage floor on GPU0.

The current installer and CLI use `scripts/stress/bee_gpu_stress.cu` for deterministic `tc_hash`, `fp64_hash` and `mem_hash` verification against stock hashes saved per GPU UUID.

> Board-to-board variation is expected. Do not assume another V100 will tolerate the same offset; repeat the ladder and hash checks on your own card.

## 4. Boot-time injection service

Unit order (see `scripts/v100-vfe-undervolt.service`): `DefaultDependencies=no`, after `systemd-modules-load`, `systemd-udevd`, and `local-fs`, **before** `v100-dual-protection`, `v100-dual-health`, `nvidia-persistenced`, and `v100-deadman.timer`. The unit is a oneshot with `RemainAfterExit=yes` and `ConditionPathExists=/etc/v100/undervolt.conf`.

`scripts/v100-vfe-undervolt.sh` supports `--dry-run` (validates config/payloads/BDFs and prints the plan; changes nothing, no root needed) and `--help`. A normal run:

1. Sources `/etc/v100/undervolt.conf` (override with `BEE_UNDERVOLT_CONF`).
2. Collects configured GPU slots `GPU0`..`GPU3` (`GPU<n>_BDF` + `GPU<n>_PAYLOAD`); aborts if none are configured, if a slot has only one of BDF/payload, if a BDF is invalid (it normalizes forms like `02:00.0` or 8-hex domains to `DDDD:BB:DD.F`), if a BDF is duplicated, or if a payload file is missing/empty/unreadable.
3. Writes `/etc/modprobe.d/zz-v100-vfe-undervolt.conf` blocking `nvidia-modeset`/`nvidia-drm` (rewritten on every run).
4. Unloads `nvidia_drm nvidia_modeset nvidia_uvm nvidia` and verifies `nvidia` is no longer loaded (error if still loaded; stop GPU processes first).
5. Runs `modprobe nvidia` and waits for each `/proc/driver/nvidia/gpus/<BDF>/registry` to appear (on mismatch it logs the BDFs actually present under `/proc/driver/nvidia/gpus`).
6. Writes each payload to its per-GPU registry as `vbios=<bytes>`.
7. Calls `nvidia-smi -L` to force adapter initialization with the overrides and logs the result to `/var/log/v100-vfe-undervolt.log`.

The BDFs and payload paths are generated by `install.sh` / `bee-undervolt autoconfig`; the injector has no hardcoded payload filenames.

## 5. Guard, deadman and fail-safe details

![Boot guard and deadman flow](../assets/guard-flow.png)

`scripts/v100-guard.py --configure` is run by `v100-dual-protection.service` (which first tries `modprobe f71882fg` with a non-fatal error). It:

- sets persistence mode on, ECC on (`nvidia-smi -e 1` when `ECC_ENFORCE=1`), the power cap (`POWER_CAP_W`, default 200 W), and the SM clock lock (`nvidia-smi -lgc 1380,1380` if `SM_CLOCK_LOCK` is set);
- sets fan PWM from `FAN_PWM` (default 217 = 85%) on channels 1..`FAN_CHANNELS` under an auto-detected `/sys/devices/platform/f71882fg.*` path (or explicit `FAN_PATH`; values `none`/`skip`/`off` disable fan control);
- samples baseline ECC/retired-page counters per GPU UUID and writes `/run/v100-guard/baseline.json`. Preexisting counters are recorded as warning-only baseline; the guard acts only on new faults.
- config parsing strips shell-style inline comments and quoted values; `nvidia-smi`, `journalctl`, `systemctl`, `pkill` are resolved from `PATH`.

If no matching GPUs are visible, the guard writes a standby baseline and runs unarmed; it does not power off or fire the deadman.

`v100-dual-health.service` runs `v100-guard.py` as `Type=notify` (`WatchdogSec=60`, `Restart=always`, `RestartSec=2`):

- A fast ECC watcher subprocess polls `nvidia-smi --loop-ms=100` for volatile and aggregate corrected/uncorrected ECC counters, retired pages, pending retirement, and ECC mode. The first new error, newly retired/pending page, or ECC-mode fault triggers the emergency path immediately.
- The main loop (`POLL_SECONDS`, default 2 s) checks new `NVRM: Xid` events since the baseline, temperature and memory temperature, ECC counters/mode, telemetry failures (8 consecutive failures trigger emergency), and thermal tiers:
  - `TEMP_WARM_C` (65 C) -> cap `POWER_WARM_W` (130 W)
  - `TEMP_HOT_C` (70 C) -> cap `POWER_HOT_W` (115 W)
  - `TEMP_CRIT_C` (75 C) -> cap `POWER_CRIT_W` (95 W) and stop `STOP_UNITS`
  - `TEMP_SHUTDOWN_C` (79 C) or `MEM_TEMP_SHUTDOWN_C` (80 C) -> emergency
  - After temperature falls to `TEMP_RECOVER_C` (60 C) for `RECOVER_SECS` (120 s), the cap is restored to `POWER_CAP_W`.
- **Emergency response** (no auto poweroff):
  1. Latches `/run/v100-guard/emergency.lock` (atomic create; later triggers are ignored).
  2. Stops configured `STOP_UNITS` (`project-neo.service`, `qwen4.service`, `chinook-qwen4.service` by default), kills known server process patterns, and terminates/kills all remaining GPU compute PIDs.
  3. Sets every GPU to `POWER_SAFE_W` (default 100 W) and sets fans to the configured duty.
  4. Writes a timestamped diagnostic snapshot `/var/log/v100-emergency-<stamp>.log` plus `/var/log/v100-emergency-latest.log`, syncs, and stays up with the latch in place.
- **Clearing the latch**: `sudo bee-undervolt emergency-clear` stops deadman timer/service and health, removes the latch, restores `POWER_CAP_W` on every GPU, and restarts `v100-dual-health.service` and `v100-deadman.timer` (verifying both active; exit 2 on any failure). Inspect the logs and ECC counters first; a persistent fault will latch again.
- When invoked externally via `v100-guard.py --emergency "<reason>"` (deadman path), the guard detects GPUs first so it can still drop power caps and snapshot.

`scripts/v100-deadman.py` is triggered by `v100-deadman.timer` (`OnBootSec=30s`, then every 5 s) via the oneshot `v100-deadman.service` (`TimeoutStartSec=45`). It does nothing when the emergency lock exists, when no heartbeat exists, when the heartbeat has `armed=false`, or when the heartbeat age is at most `V100_DEADMAN_MAX_AGE` (default 60 s). It also skips only when `v100-dual-health.service` is deliberately stopped (`ActiveState` `inactive` or `deactivating`): a crashed/`failed` guard unit is still treated as supposed-to-run, so an armed heartbeat stale beyond 60 s triggers the deadman. It then calls `v100-guard.py --emergency "<reason>"` with a 35 s timeout. The guard writes an initial armed heartbeat before its first poll, so restarting it after a long deliberate stop does not false-trigger the deadman. Stop `v100-deadman.timer` and `v100-dual-health.service` together for maintenance.

## 6. Validation checklist for a new card

1. Back up the full vBIOS and inforom before any write; record `sha256sum`.
2. Record stock `nvidia-smi -q -d CLOCK,ECC,PAGE_RETIREMENT`, stock stress power, and existing Xid events.
3. Generate a payload for your exact vBIOS version and a low offset (+20/+35/+50); do not reuse the reference offsets blindly.
4. Install without applying (CUDA toolkit/`nvcc` installed; without nvcc the installer enables only guard + deadman, exits 1, and does not enable the undervolt): `sudo ./install.sh --no-apply --gpu0-payload /path/your_gpu0.bin --gpu1-payload /path/your_gpu1.bin` (omit payload flags only if the manifest matches your vBIOS/offset).
5. Save stock reference hashes while stock: `sudo bee-undervolt verify --save-stock`.
6. Apply: `sudo bee-undervolt apply`.
7. After each offset step run:
   - `sudo bee-undervolt verify` (all three hashes must match stock)
   - `sudo bee-undervolt stress --hard --seconds 300`
   - `nvidia-smi -q -d CLOCK,ECC,PAGE_RETIREMENT` and check for new Xid events
   - confirm SM clock stays at 1380 MHz under load and power drops
8. Soak under full load for at least 10 minutes before keeping the setting.
9. Back off one step on any anomaly; keep the 200 W cap, 85% fans, ECC, and guard enabled.

Legacy kernels and ladder helpers remain in `scripts/stress/` (`verify_kernel.cu`, `verify_mma.cu`, `hard_stress.cu`, `stress_clock.py`, `ecc_guard.py`, `ecc_stress.py`) for reference.

## 7. Revert

```bash
sudo bee-undervolt uninstall --yes
sudo reboot
```

`uninstall` disables and stops `v100-vfe-undervolt.service`, `v100-dual-protection.service`, `v100-dual-health.service`, `v100-deadman.timer` (and `v100-deadman.service`), and removes `/etc/modprobe.d/zz-v100-vfe-undervolt.conf`. Because injection is RAM-only, a reboot or module reload returns to stock firmware. Physical SPI flash is never modified by this repository.

## 8. One-command installer, autoconfig and CLI

![One-command install flow](../assets/install-flow.png)

`install.sh` is the supported turnkey path:

- Checks repo files, root, `systemctl`, `python3` (and `/usr/bin/python3`), `nvidia-smi`, visible GPUs, and (unless `--no-apply`/`--force`) that no GPU compute processes are running.
- Runs a **read-only preflight before installing or copying anything**: it loads the helpers from `scripts/bee-undervolt` and validates that every GPU matches a manifest payload for its exact detected vBIOS + requested offset (size and SHA-256 checked), or has an explicit payload for GPU0/GPU1. Non-V100 GPUs, more than 4 GPUs, non-contiguous indices, non-positive offsets, unknown vBIOS versions, missing/bad payloads abort with exit 1 before any file, config, or service is changed.
- Installs payloads to `/etc/v100/bee-undervolt/payloads/`, the config template to `/etc/v100/undervolt.conf.example`, scripts to `/usr/local/sbin`, `/usr/local/libexec`, and `/usr/local/libexec/bee-undervolt`, the CLI to `/usr/local/sbin/bee-undervolt` with a `/usr/local/bin/bee-undervolt` symlink, and systemd units to `/etc/systemd/system/`.
- Compiles `scripts/stress/bee_gpu_stress.cu` with `nvcc -O3 -arch=sm_70` to `/usr/local/libexec/bee-undervolt/bee_gpu_stress`. If `nvcc` is missing or compilation fails, it warns and sets `STRESS_OK=0` (verification/stress unavailable).
- Runs `bee-undervolt autoconfig` (default offsets GPU0 `+200`, GPU1+ `+300`); failure aborts without enabling/applying anything.
- Runs `systemctl daemon-reload` and enables guard units `v100-dual-protection.service`, `v100-dual-health.service`, `v100-deadman.timer` always. It enables `v100-vfe-undervolt.service` (the undervolt) **only** when `STRESS_OK=1` (nvcc worked) or `--force` is passed. Without nvcc and without `--force` it warns, leaves the undervolt service disabled, and exits 1 without applying; guard + deadman remain installed and enabled.
- With `--no-apply`: prints next steps and exits 0 without touching the GPUs if the undervolt is enabled; otherwise exits 1 as above.
- When applying with the stress binary available: records stock deterministic hashes (`verify --save-stock`) into `/etc/v100/bee-undervolt/stock_hashes.json` only if the file does not exist or `--reset-stock-hashes` is passed; applies via `bee-undervolt apply` (`apply --force` if `--force` was passed); runs `verify` after apply and, unless `--stress-seconds 0`, `stress --hard --seconds S` (default 30 s). A failed hash save, apply, verify, or stress disables all boot services (including deadman) and exits with code 2.
- With `--force` and no stress binary: warns that stock hash recording, verify, and stress are skipped, still applies, and exits 0 (not recommended).

`install.sh` options:

| Option | Behavior |
| --- | --- |
| `--gpu0-offset N`, `--gpu1-offset N` | Positive integer MHz-equivalent offset; defaults `200` (GPU0), `300` (GPU1+) |
| `--gpu0-payload FILE`, `--gpu1-payload FILE` | Explicit payload for GPU0 or GPU1 only (copied as-is, no manifest hash check) |
| `--stress-seconds S` | Non-negative number; default 30; `0` skips only the stress run (verify still runs when the binary exists) |
| `--no-apply` | Install/enable only; do not inject now |
| `--reset-stock-hashes` | Overwrite existing stock reference hashes before apply |
| `--force` | Allow busy GPUs and allow install/apply without nvcc verification (skips stock hashes/verify/stress) |
| `-y`, `--yes` | Accepted; non-interactive is already the default |
| `--uninstall` | Disable all UnderVolta services and remove the modprobe block; delegates to `bee-undervolt uninstall --yes` when installed, then disables any remaining units; reboot restores stock |
| `-h`, `--help` | Show usage |

`autoconfig`:

- reads visible GPUs and requires 1-4 GPUs with contiguous indices `0..n-1`, every visible GPU's name containing `V100`, and positive offsets (otherwise exits with an error);
- auto-detects each card's PCI BDF + vBIOS version and matches each card independently by `(vBIOS version, requested offset)` in `payloads/manifest.tsv` (or `--payload-dir`), preferring a `GPU_HINT` equal to the GPU index; verifies the manifest payload size and SHA-256;
- validates the complete plan before touching the filesystem: unknown vBIOS/offset, missing manifest file, size mismatch, or SHA-256 mismatch aborts with `/etc/v100/undervolt.conf` unchanged and nothing copied; on success it copies matched payloads to `/etc/v100/` (re-verifying the copied hash when applicable) and writes `GPU<n>_BDF`, `GPU<n>_PAYLOAD`, and `GPU_COUNT=<detected count>` into `/etc/v100/undervolt.conf` via an atomic replace;
- explicit payloads (`--gpu0-payload` / `--gpu1-payload`) are available for GPU0/GPU1 only, copied as-is, and not size/hash-checked; GPU2/GPU3 must match the manifest;
- removes stale `GPU<n>_BDF`/`GPU<n>_PAYLOAD` entries for slots beyond the detected GPU count;
- applies the GPU0 offset/payload to GPU index 0 and the GPU1 offset (and manifest lookup) to all GPU indices >= 1;
- mixed vBIOS versions across cards work when every card is covered (manifest entry each, or explicit payload for GPU0/GPU1); unknown vBIOS versions are refused rather than guessed, and no VFE payload is auto-generated.

`/etc/v100/undervolt.conf` is sourced by the injector and parsed by the guard and CLI. Template keys: `GPU0_BDF`, `GPU0_PAYLOAD`, `GPU1_BDF`, `GPU1_PAYLOAD` (commented templates for `GPU2`/`GPU3` too), `POWER_CAP_W=200`, `POWER_SAFE_W=100`, `ECC_ENFORCE=1`, `SM_CLOCK_LOCK=1380,1380`, `FAN_PATH=auto` (`none`/`skip`/`off` disables fan control), `FAN_PWM=217`, `FAN_CHANNELS=3`, `TEMP_WARM_C=65`, `TEMP_HOT_C=70`, `TEMP_CRIT_C=75`, `TEMP_SHUTDOWN_C=79`, `MEM_TEMP_SHUTDOWN_C=80`, `TEMP_RECOVER_C=60`, `POLL_SECONDS=2`, `ECC_FAST_MS=100`, `GPU_NAME_MATCH=V100`, `GPU_COUNT=0` (autoconfig writes the detected count), `STOP_UNITS`, `NVIDIA_SMI=nvidia-smi`. Guard-only optional keys (defaults in code) include `POWER_WARM_W=130`, `POWER_HOT_W=115`, `POWER_CRIT_W=95`, `RECOVER_SECS=120`.

The guard auto-detects matching GPUs by name/UUID (no hardcoded UUIDs) and the Fintek fan path; it reads thresholds from the config.

CLI commands (all require root):

```bash
bee-undervolt status
bee-undervolt verify [--save-stock]
bee-undervolt stress [--hard] [--seconds S] [--mem-mb M] [--allow-busy]
bee-undervolt apply [--force]
bee-undervolt autoconfig [--payload-dir DIR] [--conf-template FILE] [--gpu0-offset N] [--gpu1-offset M] [--gpu0-payload FILE] [--gpu1-payload FILE]
bee-undervolt emergency-clear
bee-undervolt uninstall --yes
```

Notes:

- `status` prints config BDF/payload/safety keys, service states, emergency lock, guard heartbeat, per-GPU telemetry, and whether stock reference hashes exist.
- `verify` runs `bee_gpu_stress --mode verify --iters 20000` per GPU, validates the JSON report (mode/device/hash fields), and compares `tc_hash`, `fp64_hash`, `mem_hash` keyed by GPU UUID in `/etc/v100/bee-undervolt/stock_hashes.json`. An unreadable/corrupt reference file fails; a reference that exists but lacks this GPU's UUID fails. If the reference file is entirely missing, it prints a warning and cannot detect silent errors (not a pass); always save the reference while stock. `--save-stock` writes only if all GPUs verify cleanly.
- `stress` requires root and `/etc/v100/undervolt.conf`, refuses if `/run/v100-guard/emergency.lock` exists, runs one `bee_gpu_stress` process per GPU, refuses busy GPUs unless `--allow-busy`, uses the minimum of guarded baseline and live ECC counters for deltas, warns when the guard service is inactive, checks ECC/retired pages, new Xid, temperature shutdown line, telemetry failures, and the guard lock every 0.5 s, kills children on fault/interrupt (exit 130 on interrupt), writes `/var/log/bee-undervolt-stress-<timestamp>.log`, and ends with `verify`.
- `apply` pre-checks that configured payload files and `GPU<n>_BDF` entries exist and GPUs are visible/idle (unless `--force`), stops deadman timer/service, health, protection, and `nvidia-persistenced`, runs the injector (150 s timeout), then restarts `nvidia-persistenced` (warning only on failure), protection, health, and deadman timer. It returns 2 if injection fails (after restarting guard units) or if protection/health are not active afterwards.
- `emergency-clear` stops deadman timer/service and health, removes `emergency.lock` if present, restores `POWER_CAP_W` on every GPU, restarts health and deadman timer, verifies both are active, and returns 2 on any failure.
- `uninstall --yes` disables/stops all five units (`v100-deadman.timer`, `v100-deadman.service`, `v100-dual-health.service`, `v100-dual-protection.service`, `v100-vfe-undervolt.service`) and removes `/etc/modprobe.d/zz-v100-vfe-undervolt.conf`; returns 2 if a unit stays active or removal fails. Without `--yes` it only prints instructions and returns 1.

## 9. Harder stress and deterministic verification

`scripts/stress/bee_gpu_stress.cu` (compiled with `nvcc -O3 -arch=sm_70` to `/usr/local/libexec/bee-undervolt/bee_gpu_stress`) contains:

- a fused Tensor Core `mma.m8n8k4` + FP32 FFMA + FP64 + integer ALU kernel with deterministic per-thread outputs;
- a full-buffer HBM pattern fill/verify kernel (`uint4` streaming; pattern derived from index/pass/seed) that reports mismatches through an atomic error counter and produces per-thread hash outputs;
- a stress-only extra voltage-droop kernel (dense DFMA + FFMA + integer + HMMA) run on a concurrent stream alongside the compute kernel.
- `--mode verify` (invoked by the CLI with `--iters 20000`): runs the compute kernel, then the original two HBM fill/check passes (1 GiB default buffer, clipped to at most half of free VRAM) whose results define `mem_hash`, followed by extra integrity passes (three extra seeds including a reversed traversal, plus an inverted-pattern fill/check). Prints `BEE_STRESS_JSON` with `tc_hash`, `fp64_hash`, `mem_hash`, `mem_errors`, `ok`. The three hash values are unchanged by the extra passes; existing stock references remain valid. Any error makes `ok=false`.
- `--mode stress --workload mix|tc|mem`: `mix` runs TC/FFMA/ALU/FP64, the extra droop kernel, and HBM fill/verify chunks concurrently on separate streams until the timer ends (seeds vary per pass, checks alternate forward/reversed); `tc` runs the compute kernels only (maximum voltage droop); `mem` runs HBM fill/verify loops only (maximum memory stress, designed to catch marginal or recovered HBM pages). Each run prints `BEE_STRESS_JSON` with pass count and memory errors.

`bee-undervolt stress --hard --seconds S`:

- requires positive seconds (effective minimum 2 s); splits the run into six phases: `mix`, `tc`, `mem`, `mix`, `tc`, `mem` (under 6 s it uses one `mix`/`tc`/`mem` round);
- defaults to a 2 GiB HBM buffer; non-`--hard` `stress` runs one `mix` phase with a 512 MiB buffer. `--mem-mb 0` or omitted selects the default; negative values are rejected;
- monitors ECC/retired-page counters, new Xid events, the temperature shutdown line, telemetry failures, the guard emergency lock, and every phase's JSON report every 0.5 s; records max temperature/power and min SM clock;
- kills stress children on fault or interrupt, and after the stress phases (unless interrupted) runs a final deterministic hash `verify`; any fault, phase report failure, or hash mismatch returns nonzero (0 pass, 2 fail, 130 interrupted).

Thus `--hard` alternates concurrent TC+FFMA+FP64+ALU+HBM load, compute-only load with an extra droop kernel, and pure HBM pattern integrity, catching marginal undervolts and unstable HBM in one command.

![Verify and stress matrix](../assets/stress-matrix.png)
