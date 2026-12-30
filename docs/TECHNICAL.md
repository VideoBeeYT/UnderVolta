# Technical report - UnderVolta

## 0. Supported GPUs

UnderVolta supports **NVIDIA Tesla V100 (all form factors)** and **NVIDIA Tesla
V100S PCIe 32GB**. Both are Volta GV100 (`sm_70`).

| | Tesla V100 (all form factors) | Tesla V100S PCIe 32GB |
| --- | --- | --- |
| GPU / arch | GV100, `sm_70` | GV100, `sm_70` |
| Memory | 16/32 GB HBM2, stock 877 MHz (never changed) | 32 GB HBM2e, stock ~1107 MHz (~1134 GB/s, never changed) |
| SM clock | guard locks 1380 MHz | NOT locked to 1380 MHz; stock boost ~1597 MHz, base 1245 MHz |
| Power | 200 W guard cap, 100 W emergency safe cap | 250 W TDP / 250 W cap (per-card profile) |
| Cooling | passive dual-slot, no onboard fans | passive dual-slot, no onboard fans |
| vBIOS / payload | own exact-version dump required; our two reference vBIOS in manifest metadata | different V100S vBIOS versions; own dump required; NOT in our manifest |

- V100S uses the same RAM-only VFE mechanism but is **not in our reference
  vBIOS manifest and we have no V100S hardware on our test rig**. V100S
  undervolt settings are untested here; there are no measured V100S power-savings
  claims. Users must dump their own V100S vBIOS, check it with `--check-dump`,
  and generate payloads locally (`tools/build_vfe_payload.py`, `--gpuN-dump`,
  explicit payloads). Unknown/unsupported V100S layouts still fail closed.
- Uniform +100 offset floor applies to both; for V100S use `verify` + hard
  stress + `calibrate` (600 s soak default) and back off on any anomaly before
  persisting.
- Mixed V100 + V100S systems are handled per card: model is classified per GPU
  from the `nvidia-smi` name (V100S token checked before V100; unsupported GPUs
  refused), each card needs its own vBIOS dump and gets its own payload and
  per-GPU offset. Guard power/clock policy is per card with precedence
  `GPU<n>_POWER_CAP_W`/`GPU<n>_SM_CLOCK_LOCK` > `<MODEL>_POWER_CAP_W`/`<MODEL>_SM_CLOCK_LOCK`
  > model default > global `POWER_CAP_W`/`SM_CLOCK_LOCK` > defaults:
  - V100: `V100_POWER_CAP_W=200`, `V100_SM_CLOCK_LOCK=1380,1380` (200 W cap +
    SM 1380 MHz lock, HBM stock 877 MHz).
  - V100S: `V100S_POWER_CAP_W=250`, `V100S_SM_CLOCK_LOCK=skip` (250 W stock
    cap, no SM lock; stock boost ~1597 MHz / base 1245 MHz; HBM2e ~1107 MHz
    never changed). `skip`/`auto`/`none`/`off`/`disabled`/`no`/`false`/`0`/empty
    mean do not run `-lgc`; the guard runs `-rgc` to release any prior lock and
    logs skipped.
  - Thermal tiers, ECC, fans and emergency cap (`POWER_SAFE_W`) are shared;
    calibration uses each GPU's model power cap for its power limit/plateau
    (V100 200 W -> 210 W = 105% cap; V100S 250 W -> 262.5 W = 105% cap) and the same
    70 C TEMP_HOT_C thermal stop, without touching clocks.
  - Config records `GPU<n>_MODEL` and `GPU_MODELS`; `GPU_NAME_MATCH=V100`
    (default) accepts both models, `GPU_NAME_MATCH=V100S` restricts to V100S.
- Reference manifest rows cover only our two V100 cards (`88.00.8D.00.08` and
  `88.00.4F.00.04`); there are no V100S manifest rows.

## 1. Test hardware (reference rig - V100 cards only)

- 2x NVIDIA Tesla V100-PCIE-16GB (`sm_70`), reference BDFs `0000:02:00.0` and `0000:03:00.0`
- Reference host: Xeon E5-1650, 16 GB host RAM, Ubuntu 24.04, NVIDIA proprietary driver `580.178.04` / `580.196.07` (used during the original research and validation)
- VBIOS and payload sizes:
  - GPU0: vBIOS `88.00.8D.00.08` (16 GB V100-PCIE; full ROM dump 342,528 B, payload 339,968 B)
  - GPU1: vBIOS `88.00.4F.00.04` (16 GB V100-PCIE; full ROM dump 330,240 B, payload 327,680 B, inforom backup 17,292 B)
- Safety envelope: ECC on, 200 W power cap, 85% fan PWM via the motherboard Fintek F71889A (`f71882fg`), SM clock locked at 1380 MHz, stock HBM clock **877.5 MHz** (never overclock memory).
- **Test conditions for all reported results:** 2x V100-PCIE-16GB on the reference host above, locked SM 1380 MHz, HBM 877 MHz, 200 W cap, 85% fan duty via Fintek F71889A, ambient not controlled, limited cards and runs; results vary by workload, card and ambient.
  - **Install-time hard stress (30 s only, NOT a sustained soak):** max temp 48 C, max power 175.7 W, min SM 1380 MHz, 0 ECC/Xid/memory errors, hashes identical to stock.
  - **Sustained soak (measured):** old +300 failed after ~94 s on **GPU1 only** (Xid 172/48/13); GPU0 did NOT fail and stayed at +200. Fresh soak at per-card **GPU0 +200 / GPU1 +200** passed 300 s cleanly: 0 ECC/Xid/memory errors, hashes identical, `max_temp=65.0 C`, `max_power=191.9 W`, `min_sm=645 MHz` transient under the 65 C warm-tier 130 W cap (restored 200 W after ~120 s; idle/normal 1380 MHz). Reference rig persisted at GPU0 +200 / GPU1 +200.
- **No modified NVIDIA firmware is shipped.** The two reference boards' payloads are not in current HEAD; `payloads/` holds documentation and metadata/hashes only. Firmware payload binaries were removed from current history via rewrite; old unlinked commits may stay cached/reachable by commit SHA on GitHub until GitHub Support purges them (or the repo is recreated). Do not claim they are fully purged while cached.
- V100 and V100S cards are passive with **no onboard fans**; cooling is provided by chassis/radiator fans on the motherboard. Fan auto-detect only handles the Fintek F71889A (`f71882fg`); boards without it skip fan control cleanly or use manual `FAN_PATH`.

> The reference rig's two cards have different vBIOS versions and therefore need different payload bases and lengths. Always build each payload from that card's own vBIOS dump; never reuse another firmware's payload.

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

### 2.3 Payloads, local build and vBIOS versions (fail closed)

- **No `.bin` payloads are shipped.** `payloads/manifest.tsv` keeps only
  metadata/SHA-256 hashes of the two reference V100 boards' tested payloads;
  there are no binaries to copy. The repo contains no modified NVIDIA firmware.
  **V100S is not in the manifest** (we have no V100S reference hardware): a
  V100S card must be supplied with its own vBIOS dump/payload, and unknown or
  unsupported V100S VFE layouts fail closed just like unknown V100 layouts.
- `install.sh` / `bee-undervolt autoconfig` auto-detect **every visible card's**
  PCI BDF and vBIOS version (`nvidia-smi`). Each card is handled independently:
  1. **Explicit payload** built from that card's own dump:
     `--gpu0-payload FILE` / `--gpu1-payload FILE` (GPU0/GPU1 flags; copied
     as-is). Or
  2. **Own vBIOS dump**: `--gpu0-dump` .. `--gpu3-dump FILE`, or an
     auto-detected full dump at `/etc/v100/gpuN_vbios_backup.rom` (N = 0..3,
     e.g. `gpu0_vbios_backup.rom` / `gpu1_vbios_backup.rom`; the installer
     copies user dumps there for later auto-detection). The installer/autoconfig runs
     `python3 tools/build_vfe_payload.py --dump <full_rom.rom> --vbios
     <detected_version> --offset <positive_int> --output <out.bin>`, which
     refuses unless the dump's own vBIOS matches the detected card version and
     emits the RAM payload (`rom[0xA00:]`) with the VFE offset applied and
     checksums repaired.
- **Offsets:** the default is one **uniform +100 floor for every GPU/card**.
  GPU numbering says nothing about silicon quality. Explicit overrides are
  `--offset N` (uniform) or `--gpu0-offset N --gpu1-offset N` (per slot). Our
  tested +200/+300 offsets exist only as reference metadata and must be passed
  explicitly after understanding silicon variation. A matching vBIOS version
  does not imply an offset is safe; cards vary in silicon quality and
  soak-testing is required before raising.
- **Dump check helper:** `python3 tools/build_vfe_payload.py --check-dump FILE
  [--vbios VER]` verifies the dump is a supported V100 image and its embedded
  vBIOS matches `nvidia-smi`; it writes no payload and fails closed on
  unsupported/truncated dumps or vBIOS mismatch. The installer never unloads
  the driver or automates dumping: dump with NVFlash read-only `--save` or the
  Linux sysfs ROM interface, then pass `--gpuN-dump FILE` or place at
  `/etc/v100/gpuN_vbios_backup.rom`.
- **Smart calibration:** `install.sh --calibrate [--soak-seconds S]
  [--max-offset N] [--persist]` or `bee-undervolt calibrate [--soak-seconds S]
  [--max-offset N] [--dry-run]` searches per GPU from the uniform +100 floor.
  Defaults: start +100, step +50, max offset 250 (allowed up to hard max 500,
  must be >= 100), probe 15 s screening, backoff 50 (one full +50 step, MHz-equivalent), plateau threshold
  2.5 W, final soak **300 s** (`--soak-seconds 60` is faster/less conservative;
  `0` skips soak). For each GPU it generates candidate payloads from that
  card's own dump, applies each step, runs quick stress/verify probes, and stops
  on a power plateau (<2.5 W gain), temperature safety limit or >105% cap anomaly, max offset,
  or any fault (hash/ECC/Xid/temp/memory/guard latch). **Every stop (plateau,
  thermal limit, power >105% cap anomaly, reached max) applies the backoff
  (default 50, one full +50 step)** (`chosen = max(+100, candidate - backoff)`),
  so calibration never selects the exact top tested offset without margin. A
  fault backs off by the backoff (default 50) from the last safe offset (abort
  if the +100 floor fails). After all GPUs settle it applies the chosen offsets
  and runs the final soak; soak failure backs off by the backoff (default 50)
  and retries once, still failing aborts. `install.sh --calibrate` requires own
  dumps for every GPU and rejects `--offset`/`--gpu*-offset`, `--gpuN-payload`,
  and `--no-apply`; it requires the nvcc-built stress binary. It writes chosen
  per-GPU payloads/offsets (`GPU<n>_OFFSET`) to `/etc/v100/undervolt.conf` and
  leaves the RAM override applied for the current boot without enabling boot
  persistence. With defaults expect roughly **6-8 minutes** (up to four 15 s
  probes at the default max +250 plus apply/verify overhead plus a 600 s soak); `--soak-seconds 60`
  takes roughly 2-3 minutes but is less conservative.
- **Mixed/different vBIOS versions across cards are supported only if every
  card is covered** by its own dump/payload. Our reference rig is mixed:
  `88.00.8D.00.08` on GPU0 and `88.00.4F.00.04` on GPU1.
- **Unknown vBIOS, mismatched dump vBIOS, or missing payload/dump fails
  closed:** the installer preflight aborts before installing or changing
  anything; standalone autoconfig exits with config unchanged. No offset is
  guessed and no other firmware's payload is reused.
- **UnderVolta does not obtain or invent VFE layouts** for arbitrary unknown
  vBIOS versions and does not download firmware. For a firmware whose VFE
  layout is unknown, the user must derive a payload from their own dump with
  the upstream tools (`payloads/README.md`, sections 2.2 and 6) and supply it
  explicitly. Building from a user's own dump with
  `tools/build_vfe_payload.py` is local editing of that dump only.

## 3. Ladder results (our 2 cards only)

**Conditions (V100 cards only; no V100S measurements exist):** 2x Tesla V100-PCIE-16GB, SM clock locked 1380 MHz, HBM 877 MHz, 200 W power cap, 85% fan PWM via Fintek F71889A motherboard controller, 60 s full Tensor Core stress (`stress_clock.py` hard load; legacy `hard_stress.cu` 8 s runs, 29 samples for the ladder). Limited runs and only two V100 cards; results vary with workload, card and ambient. We do not promise these savings on every job, and none of these numbers are V100S results (V100S is untested on our rig; no V100S savings are claimed).

This ladder is the original research data (short tests) on our two cards. Full logs are in `results/`. **The +300 power values below are short tests only; they are NOT sustained results:** a live 300 s soak at the old +300 failed on GPU1 after ~94 s, so +300 must not be presented as safe or sustained.

| Test | Duration | Result on reference rig |
| --- | ---: | --- |
| Install-time hard stress (NOT a sustained soak) | 30 s | max temp 48 C, max power 175.7 W, min SM clock 1380 MHz, 0 ECC/Xid/memory errors, hashes identical to stock |
| Sustained soak at old +300 | failed at ~94 s | FAILED on **GPU1 only**: Xid 172 (`LRF, Uncorrectable SRAM error in GPC 5 TPC 2`), Xid 48 uncorrectable ECC, Xid 13 Graphics Exception. Guard's 100 ms ECC watcher latched `emergency.lock` and halted workloads cleanly at 61 C / 186.2 W / 1380 MHz. GPU0 did NOT fail and stayed at +200 |
| Sustained soak at corrected per-card offsets (GPU0 +200 / GPU1 +200) | 300 s (6 phases x 50 s: mix/tc/mem x2) | **STRESS OK**; 0 ECC/Xid/memory errors; deterministic hashes identical to stock on both GPUs; `max_temp=65.0 C`, `max_power=191.9 W`, `min_sm=645 MHz`. 65 C hit the guard warm tier: temporary 130 W cap restored to 200 W after ~120 s cooldown; min SM 645 MHz was transient under that cap (idle/normal 1380 MHz). Reference rig persisted at GPU0 +200 / GPU1 +200 |

The 48 C / 175.7 W figures come from the 30 s install-time hard stress only and
must not be read as sustained temperature/power. After the GPU1 +300 failure,
GPU1 was moved off +300 while GPU0 stayed at +200 (and later passed a 300 s soak at +200) (GPU0 did not fail); the
fresh 300 s soak at **GPU0 +200 / GPU1 +200** passed cleanly as above. Results
depend on workload, card, cooling and ambient; ambient was not controlled.

| Offset | GPU0 power | GPU1 power | Notes |
| ---: | ---: | ---: | --- |
| stock | 113 W | 114 W | baseline |
| +50 | - | 109 W | |
| +75 | - | 107 W | |
| +100 | - | 105 W | |
| +125 | - | 103 W | |
| +150 | - | 102 W | |
| +175 | - | 98 W | |
| +100 | - | - | uniform default floor for every GPU/card (starting point) |
| +200 | 94 W | 97 W | reference result on our cards (explicit opt-in only; default is uniform +100) |
| +250 | - | 92 W | |
| +300 | **88 W** | **91-92 W** | reference result on our cards (explicit opt-in only); GPU0 +300 validated clean |
| +400 | 87 W | ~92 W | voltage floor, no useful gain |
| +500 | 87 W | ~92 W | backed off |

SM clocks stayed at 1380 MHz (max reported 1380 MHz) during all runs; temperatures were 33-38 C with 85% fans; ECC and retired pages were unchanged.

### Correctness and stability gates

- Legacy FFMA result hash stock vs undervolt: `5ba3c6512d4c5886` (identical)
- Legacy MMA result hash stock vs undervolt: `d97072205727570d` (identical)
- 60 s `hard_stress` short soak with tensor + FFMA loads clean per card (short tests only; a 300 s soak at +300 later failed on GPU1 as above)
- ECC corrected/uncorrected 0/0, retired pages 0/0, no Xid events during the short validation
- Live sustained checks: 300 s at old +300 FAILED on **GPU1 only** (~94 s, Xid 172 LRF SRAM error in GPC 5 TPC 2 + Xid 48 uncorrectable ECC + Xid 13 Graphics Exception; guard halted workloads at 61 C / 186.2 W / 1380 MHz). GPU0 did NOT fail and stayed at +200. Corrected test-rig offsets are GPU0 +200 / GPU1 +200; fresh 300 s soak at that configuration passed (STRESS OK, 0 ECC/Xid/memory errors, hashes identical, `max_temp=65.0 C`, `max_power=191.9 W`, `min_sm=645 MHz` transient under warm-tier 130 W cap restored after ~120 s).
- Undervolt failure modes can be **silent wrong results**, not just crashes. The default for new/unknown cards is the uniform +100 floor because cards vary in silicon quality and a matching vBIOS does not make an offset safe; offsets are expected to differ per card (calibrate chooses per GPU). Use smart `calibrate` (default 600 s soak) or a full 600 s soak before persisting/raising.

The current installer and CLI use `scripts/stress/bee_gpu_stress.cu` for deterministic `tc_hash`, `fp64_hash` and `mem_hash` verification against stock hashes saved per GPU UUID.

> Board-to-board variation is expected. Start at the uniform +100 default, run smart `calibrate` or soak-test (`verify` + `stress --hard`), and raise only after clean results. Do not assume another V100 will tolerate our +200/+300; repeat the ladder/calibration and hash checks on your own card.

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

- classifies each GPU as V100 or V100S (rejecting unsupported GPUs) and applies per-card model policy: persistence on, ECC on (`nvidia-smi -e 1` when `ECC_ENFORCE=1`), per-card power cap (`GPU<n>_POWER_CAP_W` > `<MODEL>_POWER_CAP_W` > model default > global `POWER_CAP_W`; V100 200 W, V100S 250 W) and per-card SM clock lock (V100 `-lgc 1380,1380`; V100S lock skipped and `-rgc` releases any prior lock when the setting is `skip`/`auto`/`none`/`off`/etc.). HBM clocks are never touched (V100 877 MHz, V100S ~1107 MHz);
- sets normal-operation chassis fan duty from `FAN_MODE` / `FAN_PWM` on channels 1..`FAN_CHANNELS` only when a supported controller is present. `FAN_MODE=quiet` (default) = 85% = raw PWM 217; `FAN_MODE=max` = 100% = raw PWM 255 (for cards that overheat/heavy load); `FAN_MODE=custom` = raw `FAN_PWM` 0-255 (217=85%, 255=100%; values >255 clamp to 255, invalid/negative fall back to 217; custom 0 stops normal-operation fans and logs a warning). `quiet`/`max` ignore `FAN_PWM`; an invalid/missing `FAN_MODE` falls back to `quiet`. Auto-detect handles only the motherboard Fintek F71889A (`f71882fg`, `/sys/devices/platform/f71882fg.*`); an explicit `FAN_PATH` can point at a compatible sysfs controller; values `none`/`skip`/`off` disable fan control cleanly with a skipped/no-controller log (never a failure). V100 and V100S cards are passive with no onboard fans; cooling comes from chassis/radiator fans on the motherboard;
- samples baseline ECC/retired-page counters per GPU UUID and writes `/run/v100-guard/baseline.json`. Preexisting counters are recorded as warning-only baseline; the guard acts only on new faults.
- config parsing strips shell-style inline comments and quoted values; `nvidia-smi`, `journalctl`, `systemctl`, `pkill` are resolved from `PATH`.

If no matching GPUs are visible, the guard writes a standby baseline and runs unarmed; it does not power off or fire the deadman.

`v100-dual-health.service` runs `v100-guard.py` as `Type=notify` (`WatchdogSec=60`, `Restart=always`, `RestartSec=2`):

- A fast ECC watcher subprocess polls `nvidia-smi --loop-ms=100` for volatile and aggregate corrected/uncorrected ECC counters, retired pages, pending retirement, and ECC mode. The first new error, newly retired/pending page, or ECC-mode fault triggers the emergency path immediately.
- The main loop (`POLL_SECONDS`, default 2 s) checks new `NVRM: Xid` events since the baseline, temperature and memory temperature, ECC counters/mode, telemetry failures (8 consecutive failures trigger emergency), and thermal tiers:
  - `TEMP_WARM_C` (65 C) -> cap `POWER_WARM_W` (130 W)
  - `TEMP_HOT_C` (70 C) -> cap `POWER_HOT_W` (115 W)
  - `TEMP_CRIT_C` (75 C) -> cap `POWER_CRIT_W` (95 W), stop `STOP_UNITS`, and force fans to full (100% = raw PWM 255)
  - `TEMP_SHUTDOWN_C` (79 C) or `MEM_TEMP_SHUTDOWN_C` (80 C) -> emergency
  - After temperature falls to `TEMP_RECOVER_C` (60 C) for `RECOVER_SECS` (120 s), the cap is restored to `POWER_CAP_W`.
  - **Fan fail-safe:** during normal polling, if any GPU reaches critical temperature (GPU >= `TEMP_CRIT` 75 C default, or memory temperature >= `MEM_TEMP_SHUTDOWN_C - 5` = 75 C default), the guard calls `fan_full()` -> raw PWM 255 (100%) regardless of `FAN_MODE`/`FAN_PWM`; otherwise it applies the configured normal mode (`quiet` 217 / `max` 255 / `custom` `FAN_PWM`). Telemetry/monitor failures also force 255 before emergency stop. `quiet`/`hot`/`warm` normal tiers below critical keep the configured normal duty. Thus emergency/critical paths always force full fans and never lower them; a custom low/zero duty only applies during non-critical normal operation.
- **Emergency response** (no auto poweroff):
  1. Latches `/run/v100-guard/emergency.lock` (atomic create; later triggers are ignored).
  2. Stops configured `STOP_UNITS` (empty by default; optional comma-separated systemd units for your inference service, missing units ignored), kills known server process patterns, and terminates/kills all remaining GPU compute PIDs.
  3. Sets every GPU to `POWER_SAFE_W` (default 100 W) and **forces fans to full speed (100% = raw PWM 255)** when a fan controller is configured, regardless of `FAN_MODE` (`quiet`/`max`/`custom`) or `FAN_PWM`. The default normal mode stays quiet 85% (raw PWM 217).
  4. Writes a timestamped diagnostic snapshot `/var/log/v100-emergency-<stamp>.log` plus `/var/log/v100-emergency-latest.log`, syncs, and stays up with the latch in place.
- **Clearing the latch**: `sudo bee-undervolt emergency-clear` stops deadman timer/service and health, removes the latch, restores `POWER_CAP_W` on every GPU, **restarts `v100-dual-protection.service` so `guard --configure` records a fresh ECC/Xid baseline**, then restarts `v100-dual-health.service` and `v100-deadman.timer` (verifying both active; exit 2 on any failure). Without that protection reconfigure, persistent aggregate ECC counters from the fault can immediately re-latch the lock when health restarts. Aggregate double-bit counters can persist until driver reload; after our GPU1 Xid 48 failure, GPU1 was moved off +300 while GPU0 stayed at +200 (and later passed a 300 s soak at +200), and the fresh 300 s soak at GPU0 +200 / GPU1 +200 passed cleanly (max temp 65.0 C, max power 191.9 W, 0 errors, hashes identical). Inspect the logs and ECC counters first; if a real hardware-like fault recurs at the lower offset, revert to stock.
- When invoked externally via `v100-guard.py --emergency "<reason>"` (deadman path), the guard detects GPUs first so it can still drop power caps and snapshot.

`scripts/v100-deadman.py` is triggered by `v100-deadman.timer` (`OnBootSec=30s`, then every 5 s) via the oneshot `v100-deadman.service` (`TimeoutStartSec=45`). It does nothing when the emergency lock exists, when no heartbeat exists, when the heartbeat has `armed=false`, or when the heartbeat age is at most `V100_DEADMAN_MAX_AGE` (default 60 s). It also skips only when `v100-dual-health.service` is deliberately stopped (`ActiveState` `inactive` or `deactivating`): a crashed/`failed` guard unit is still treated as supposed-to-run, so an armed heartbeat stale beyond 60 s triggers the deadman. It then calls `v100-guard.py --emergency "<reason>"` with a 35 s timeout. The guard writes an initial armed heartbeat before its first poll, so restarting it after a long deliberate stop does not false-trigger the deadman. Stop `v100-deadman.timer` and `v100-dual-health.service` together for maintenance.

## 6. Validation checklist for a new card

1. Back up each card's own full vBIOS read-only (NVFlash `--save` or Linux sysfs `/sys/bus/pci/devices/<BDF>/rom`; never flash/write), record `sha256sum`, confirm `--check-dump` and that its vBIOS equals `nvidia-smi` on that card. Reference PCIe 16GB full sizes are ~330,240 / 342,528 B (other models may differ). Save as `/etc/v100/gpuN_vbios_backup.rom` or pass paths with `--gpuN-dump`.
2. Record stock `nvidia-smi -q -d CLOCK,ECC,PAGE_RETIREMENT`, stock stress power, and existing Xid events.
3. Run a **try-only install** at the uniform +100 default (CUDA toolkit/`nvcc` installed):
   `sudo ./install.sh --gpu0-dump /path/gpu0_vbios_backup.rom --gpu1-dump /path/gpu1_vbios_backup.rom`
   or let smart calibration search offsets: add `--calibrate [--soak-seconds 600] [--max-offset 250]` (soak default 600; 60 = faster/less conservative; max-offset allowed up to 500).
   This builds payloads locally from the dumps, records stock hashes, applies the RAM override for this boot only, verifies and hard-stresses, and leaves persistent boot units disabled. Without `nvcc` it exits 1 without applying. `--no-apply` starts only the transient guard for inspection.
4. After each offset step (or after calibration) run:
   - `sudo bee-undervolt verify` (all three hashes must match stock)
   - `sudo bee-undervolt stress --hard --seconds 300`
   - `nvidia-smi -q -d CLOCK,ECC,PAGE_RETIREMENT` and check for new Xid events
   - confirm SM clock stays at 1380 MHz under load and power drops
5. Run a full 600 s soak under full load (and ideally a longer session), then reboot to confirm stock returns (try mode is RAM-only). Our old +300 failed a 300 s soak on GPU1 after ~94 s; do not persist after only the 30 s install stress.
6. Raise offsets only after clean results (smart `calibrate` with its 600 s default soak/backoff, or rerun try with explicit `--offset` / `--gpu0-offset` / `--gpu1-offset` and a 600 s soak). Do not jump to our +200/+300 reference values; those were short tests on our two cards only and +300 failed a 300 s soak on GPU1. A matching vBIOS does not make an offset safe.
7. After clean soak and reboot tests, persist: `sudo bee-undervolt persist` or `sudo ./install.sh ... --persist`. Reboot, check `status`, `verify`, `stress --hard --seconds 300`, fan duty/RPM mapping, and guard logs.
8. Back off one step on any anomaly; keep the 200 W cap, 85% fan duty (or chassis cooling), ECC, and guard enabled.

For **V100S PCIe 32GB**: use the same try/verify/stress/calibrate flow, but
dump the V100S card's own vBIOS (not in manifest, no V100S hardware tested on
our rig; no V100S savings claims), keep its 250 W cap and skipped SM clock lock
(auto boost ~1597 / base 1245), never change its ~1107 MHz HBM clock, apply
only the uniform +100 floor initially, and persist only after a clean 300 s
soak/calibration with backoff on any anomaly. Unsupported V100S VFE layouts
fail closed.

Legacy kernels and ladder helpers remain in `scripts/stress/` (`verify_kernel.cu`, `verify_mma.cu`, `hard_stress.cu`, `stress_clock.py`, `ecc_guard.py`, `ecc_stress.py`) for reference.

## 7. Revert

Try mode (default) is RAM-only: `sudo reboot` restores stock firmware and the boot units are not enabled.

Persisted mode:

```bash
sudo bee-undervolt uninstall --yes
sudo reboot
```

`uninstall` disables and stops `v100-vfe-undervolt.service`, `v100-dual-protection.service`, `v100-dual-health.service`, `v100-deadman.timer` (and `v100-deadman.service`), and removes `/etc/modprobe.d/zz-v100-vfe-undervolt.conf`. Because injection is RAM-only, a reboot or module reload returns to stock firmware. Physical SPI flash is never modified by this repository. For panic-free emergency recovery (emergency latch, rescue-mode commands, cold power cycle, post-recovery verification, and what not to do), see [RECOVERY.md](RECOVERY.md).

## 8. One-command installer, autoconfig and CLI

![One-command install flow](../assets/install-flow.png)

`install.sh` is the supported path and defaults to **try-before-boot at the uniform +100 floor**: it applies the RAM override for the current boot only, verifies and hard-stresses, and does **not** enable persistent boot units. `--calibrate` replaces the fixed floor with smart per-GPU calibration (15 s screening probes, plateau/fault/limit stop, 50 safety backoff (one full +50 step) on every stop, default 600 s final soak; incompatible with offset flags, `--gpuN-payload`, and `--no-apply`; boot units remain disabled unless `--persist`). `--persist` opts into boot persistence after success; `--fan-discover` runs fan discovery after autoconfig.

- Checks repo files, root, `systemctl`, `python3` (and `/usr/bin/python3`), `nvidia-smi`, visible GPUs, and (unless `--no-apply`/`--force`) that no GPU compute processes are running.
- `--calibrate` requires the nvcc-built stress/verify binary even with `--force`, rejects `--offset`/`--gpu*-offset`, `--gpuN-payload`, and `--no-apply`, and requires the user's own vBIOS dump for every detected GPU; it runs `bee-undervolt calibrate [--soak-seconds S] [--max-offset N]` before the installer's final verify + hard stress. With `--persist` success enables the four boot units afterward; otherwise boot units remain off.
- Runs a **read-only preflight before installing or copying anything**: every GPU must have an explicit payload (`--gpuN-payload`), a dump (`--gpuN-dump` or auto-detected `/etc/v100/gpuN_vbios_backup.rom`, N = 0..3; installer copies `--gpuN-dump` files there after preflight). A dump's vBIOS must match the detected card; if a generated payload matches a manifest metadata row its size/SHA-256 must match or it is refused. Unsupported GPUs (only V100/V100S are accepted), more than 4 GPUs, non-contiguous indices, non-positive offsets, unknown/mismatched vBIOS, or missing payload/dump abort with exit 1 before any file, config, or service is changed.
- Installs only metadata/docs from `payloads/` (no `.bin` firmware), the config template, scripts, CLI with symlinks, and systemd units.
- Compiles `scripts/stress/bee_gpu_stress.cu` with `nvcc -O3 -arch=sm_70` to `/usr/local/libexec/bee-undervolt/bee_gpu_stress`. If `nvcc` is missing or compilation fails, it warns and sets `STRESS_OK=0`.
- Builds payloads from the user's own vBIOS dumps by calling
  `python3 tools/build_vfe_payload.py --dump <full_rom.rom> --vbios <detected_version> --offset <positive_int> --output <out.bin>`
  (the tool exits nonzero if the dump's own vBIOS does not match `--vbios` or the layout is unsupported), copies user dumps to `/etc/v100/gpuN_vbios_backup.rom` for later auto-detection, then runs `bee-undervolt autoconfig` to copy payloads to `/etc/v100/` and atomically write `/etc/v100/undervolt.conf`. Explicit payloads are copied as-is. Failure aborts without applying. The installer validates dump paths and errors with hints naming NVFlash/sysfs dump and `--check-dump`; it never unloads the driver or automates dumping.
- **Try mode (default):** disables any previously enabled persistent boot units for the next boot and starts protection/health/deadman transiently for this boot only. Without `nvcc` (and without `--force`) it warns, starts guard transiently on stock, does not apply the undervolt, does not enable boot units, and exits 1.
- With `--fan-discover`: runs `/usr/local/libexec/v100-fan-max.sh --discover` after autoconfig; on failure warns and continues with `FAN_PATH=auto`.
- With `--no-apply`: installs files/config, starts the guard transiently on stock without applying or persisting, and exits 0 (`--no-apply --persist` is rejected; missing nvcc only warns).
- When applying with the stress binary available: records stock deterministic hashes (`verify --save-stock`) into `/etc/v100/bee-undervolt/stock_hashes.json` only if the file does not exist or `--reset-stock-hashes` is passed; applies the RAM override for the current boot via `bee-undervolt apply` (`apply --force` if `--force` passed); runs `verify` after apply and, unless `--stress-seconds 0`, `stress --hard --seconds S` (default 30 s). Any failure rolls back (stops/disables boot services) and exits 2.
- **`--persist`:** enables the four boot units (`v100-vfe-undervolt.service`, `v100-dual-protection.service`, `v100-dual-health.service`, `v100-deadman.timer`) only after the try validation succeeds. Without `--persist`, nothing is enabled at boot and a reboot restores stock.
- With `--force` and no stress binary: warns that stock hash recording, verify, and stress are skipped, still applies for this boot, and exits 0 (not recommended).

`install.sh` options:

| Option | Behavior |
| --- | --- |
| `--offset N` | Explicit uniform positive offset for ALL GPUs (overrides default +100) |
| `--gpu0-offset N`, `--gpu1-offset N` | Explicit per-slot positive offsets; both default **`100`** (uniform floor; GPU index says nothing about silicon); explicit +200/+300 only after understanding risk |
| `--calibrate` | Smart per-GPU search from uniform +100 floor (+50 steps, 15 s screening probes, 2.5 W plateau/fault stop, 50 backoff (one full +50 step)); runs `bee-undervolt calibrate`, then final verify + hard stress; incompatible with offset flags, `--gpuN-payload`, and `--no-apply`; requires own dumps for all GPUs and stress binary; boot units stay off unless `--persist` |
| `--soak-seconds S` | With `--calibrate`: final soak seconds (default 600 from CLI; 60 = faster/less conservative; `0` skips soak); rejected without `--calibrate` |
| `--max-offset N` | With `--calibrate`: max offset to try (default 250, allowed 100..500); rejected without `--calibrate` |
| `--gpu0-dump`..`--gpu3-dump FILE` | Full vBIOS dump for that card; payload built locally from it for the detected vBIOS + offset and checked against manifest metadata when a row matches; cannot combine with `--gpuN-payload` for the same GPU |
| `--gpu0-payload`..`--gpu3-payload FILE` | Explicit payload for that GPU (from that card's own dump; copied as-is) |
| `--stress-seconds S` | Non-negative number; default 30; `0` skips only the stress run (verify still runs when the binary exists) |
| `--persist` | Enable the four boot units after successful validation; rejected with `--no-apply` |
| `--fan-mode MODE` | Normal fan speed: `quiet` (85% = raw PWM 217, default), `max` (100% = raw PWM 255, for hot cards), or `custom` (uses `FAN_PWM`). Written to `/etc/v100/undervolt.conf`; emergency/critical guard paths always force 255 regardless |
| `--fan-pwm N` | Custom raw PWM 0-255 (217=85%, 255=100%); implies `--fan-mode custom` if `--fan-mode` is omitted; ignored with a warning in quiet/max; custom 0 allowed but not recommended; non-integer or out-of-range values are rejected by the installer |
| `--fan-discover` | Run `v100-fan-max.sh --discover` after autoconfig and persist the fan mapping; failure warns and continues with `FAN_PATH=auto` |
| `--no-apply` | Install files/config and start guard transiently on stock only; exits 0 (missing nvcc only warns); no apply, no persistence |
| `--reset-stock-hashes` | Overwrite existing stock reference hashes before apply |
| `--force` | Allow busy GPUs and allow install/apply without nvcc verification (skips stock hashes/verify/stress) |
| `-y`, `--yes` | Accepted; non-interactive is already the default |
| `--uninstall` | Disable all UnderVolta services and remove the modprobe block; delegates to `bee-undervolt uninstall --yes` when installed, then disables any remaining units; reboot restores stock |
| `-h`, `--help` | Show usage (authoritative for this version) |

Payload generation tool:

```bash
python3 tools/build_vfe_payload.py --dump /path/gpu0_vbios_backup.rom --vbios 88.00.8D.00.08 --offset 20 --output /path/gpu0_plus20.bin
```

It reads the user's own full vBIOS dump, checks that its vBIOS version matches `--vbios` (fail closed), applies the VFE curve offset to Image3 NPDS data, repairs checksums, and writes the `rom[0xA00:]` payload. It never downloads or embeds firmware and cannot fabricate VFE layouts for unknown vBIOS versions. Check a dump without building a payload via `python3 tools/build_vfe_payload.py --check-dump FILE [--vbios VER]` (fails closed on vBIOS mismatch or unsupported/truncated dumps).

`autoconfig`:

- reads visible GPUs and requires 1-4 GPUs with contiguous indices `0..n-1`, every visible GPU's name containing `V100`, and positive offsets (default uniform +100 for every GPU; otherwise exits with an error);
- auto-detects each card's PCI BDF + vBIOS version. Each card is handled independently: explicit payload (`--gpuN-payload`), dump (`--gpuN-dump` or auto-detected `/etc/v100/gpu0_vbios_backup.rom` / `gpu1_vbios_backup.rom`) built via `tools/build_vfe_payload.py`, or (if matching metadata rows exist) a manifest payload file supplied via `--payload-dir`; `payloads/manifest.tsv` itself ships metadata/hashes only, no binaries;
- validates the complete plan before touching the filesystem: unknown/mismatched vBIOS, missing payload/dump, invalid dump, size/SHA-256 mismatch aborts with `/etc/v100/undervolt.conf` unchanged and nothing copied. On success it copies payloads to `/etc/v100/` and writes `GPU<n>_BDF`, `GPU<n>_PAYLOAD`, and `GPU_COUNT=<detected count>` into `/etc/v100/undervolt.conf` via atomic replace;
- missing payload/dump errors name the `--gpuN-dump` / `--gpuN-payload` option to use; fail-closed, never reusing another firmware's payload;
- removes stale `GPU<n>_BDF`/`GPU<n>_PAYLOAD` entries for slots beyond the detected GPU count;
- applies the GPU0 offset/payload to GPU index 0 and the GPU1 offset to all GPU indices >= 1;
- mixed vBIOS versions across cards work when every card is covered by its own dump/payload.

`/etc/v100/undervolt.conf` is sourced by the injector and parsed by the guard and CLI. Template keys: `GPU0_BDF`, `GPU0_PAYLOAD`, `GPU1_BDF`, `GPU1_PAYLOAD` (commented templates for `GPU2`/`GPU3` too; autoconfig records per-card `GPU<n>_MODEL` + `GPU_MODELS`; calibration records selected `GPU<n>_OFFSET`), `V100_POWER_CAP_W=200`, `V100_SM_CLOCK_LOCK=1380,1380`, `V100S_POWER_CAP_W=250`, `V100S_SM_CLOCK_LOCK=skip` (optional per-slot `GPU<n>_POWER_CAP_W` / `GPU<n>_SM_CLOCK_LOCK` override model keys; `SM_CLOCK_LOCK=skip|auto|none|off|disabled|no|false|0|""` disables the lock), `POWER_CAP_W=200`, `POWER_SAFE_W=100`, `ECC_ENFORCE=1`, `SM_CLOCK_LOCK=1380,1380`, `FAN_PATH=auto` (only Fintek F71889A auto-detect; `none`/`skip`/`off` disables fan control cleanly), `FAN_MODE=quiet` (`quiet` = 85%/raw PWM 217 default; `max` = 100%/raw PWM 255; `custom` = raw `FAN_PWM` 0-255; quiet/max ignore `FAN_PWM`), `FAN_PWM=217`, `FAN_CHANNELS=3`, optional `FAN_PWM_CHANNELS` (explicit PWM channel list), `TEMP_WARM_C=65`, `TEMP_HOT_C=70`, `TEMP_CRIT_C=75`, `TEMP_SHUTDOWN_C=79`, `MEM_TEMP_SHUTDOWN_C=80`, `TEMP_RECOVER_C=60`, `POLL_SECONDS=2`, `ECC_FAST_MS=100`, `GPU_NAME_MATCH=V100` (accepts both V100 and V100S; set `V100S` to require V100S only), `GPU_COUNT=0` (autoconfig writes the detected count), `STOP_UNITS`, `NVIDIA_SMI=nvidia-smi`. Guard-only optional keys (defaults in code) include `POWER_WARM_W=130`, `POWER_HOT_W=115`, `POWER_CRIT_W=95`, `RECOVER_SECS=120`.

The guard auto-detects matching GPUs by name/UUID (no hardcoded UUIDs) and the Fintek F71889A fan path; if no supported controller exists it skips fan control cleanly and reports it. V100 and V100S cards are passive with no onboard fans.

**Fan discovery/linking:** `sudo /usr/local/libexec/v100-fan-max.sh --discover [--dry-run] [--no-thermal]` scans hwmon/platform PWM channels and `fan*_input` RPM sensors, safely pulses each PWM channel one at a time (bounded duty, original state restored), maps PWM to RPM sensors (handling Fintek channel-index offsets), optionally runs a short bounded GPU warmup with `bee_gpu_stress` to correlate GPU temperature response, then persists `FAN_PATH` and `FAN_PWM_CHANNELS` in `/etc/v100/undervolt.conf` and verifies duty readback. Selection prefers GPU-thermal-linked channels, then RPM-responsive channels, then controllable-PWM fallback (warns response unconfirmed). It refuses if an emergency lock exists or GPUs are too hot. Boards with no controllable PWM fans cleanly persist `FAN_PATH=skip`. `FAN_PATH=auto` only auto-detects Fintek F71889A (`f71882fg`); other controllers need an explicit compatible sysfs path or manual cooling policy. Without `FAN_PWM_CHANNELS`, channels `1..FAN_CHANNELS` are used.

CLI commands (all require root):

```bash
bee-undervolt status
bee-undervolt verify [--save-stock]
bee-undervolt stress [--hard] [--seconds S] [--mem-mb M] [--allow-busy]
bee-undervolt apply [--force]
bee-undervolt calibrate [--start-offset 100] [--max-offset 250] [--step 50] [--backoff 50] [--probe-seconds 15] [--soak-seconds 600] [--plateau-w 2.5] [--mem-mb 512] [--gpu0-dump F] .. [--gpu3-dump F] [--dry-run]
bee-undervolt fan [quiet|max|custom] [--pwm N] [--dry-run]
bee-undervolt persist
bee-undervolt autoconfig [--payload-dir DIR] [--conf-template FILE] [--gpu0-offset N] [--gpu1-offset M] [--gpu0-dump FILE] .. [--gpu3-dump FILE] [--gpu0-payload FILE] .. [--gpu3-payload FILE]
bee-undervolt emergency-clear
bee-undervolt uninstall --yes
```

Notes:

- `status` prints config BDF/payload/safety keys (including `FAN_MODE`, `FAN_PATH`, `FAN_PWM`), a `fan mode: <mode> -> effective PWM <N>/255 (<pct>%)` line, service states, emergency lock, guard heartbeat, per-GPU telemetry, and whether stock reference hashes exist.
- `fan` with no arguments prints current mode/effective PWM; `fan quiet` sets 85% (raw PWM 217, default), `fan max` sets 100% (raw PWM 255 for hot cards), `fan custom --pwm N` sets raw PWM 0-255 (or reuses a valid configured `FAN_PWM` if `--pwm` omitted). It validates/normalizes input, writes `/etc/v100/undervolt.conf` atomically, applies via `v100-fan-max.sh` when present, and restarts `v100-dual-health.service` so the guard reloads the new mode; `--dry-run` previews without writing/touching fans. While `/run/v100-guard/emergency.lock` exists, fan changes are refused (fans are held at emergency full 100%; inspect and `emergency-clear` first). Emergency/critical guard full-fan behavior is never weakened; setting `quiet`/`max` leaves `FAN_PWM` unchanged so a later switch back to `custom` restores the prior custom value.
- `verify` runs `bee_gpu_stress --mode verify --iters 20000` per GPU, validates the JSON report (mode/device/hash fields), and compares `tc_hash`, `fp64_hash`, `mem_hash` keyed by GPU UUID in `/etc/v100/bee-undervolt/stock_hashes.json`. An unreadable/corrupt reference file fails; a reference that exists but lacks this GPU's UUID fails. If the reference file is entirely missing, it prints a warning and cannot detect silent errors (not a pass); always save the reference while stock. `--save-stock` writes only if all GPUs verify cleanly.
- `stress` requires root and `/etc/v100/undervolt.conf`, refuses if `/run/v100-guard/emergency.lock` exists, runs one `bee_gpu_stress` process per GPU, refuses busy GPUs unless `--allow-busy`, uses the minimum of guarded baseline and live ECC counters for deltas, warns when the guard service is inactive, checks ECC/retired pages, new Xid, temperature shutdown line, telemetry failures, and the guard lock every 0.5 s, kills children on fault/interrupt (exit 130 on interrupt), writes `/var/log/bee-undervolt-stress-<timestamp>.log`, and ends with `verify`.
- `apply` pre-checks that configured payload files and `GPU<n>_BDF` entries exist and GPUs are visible/idle (unless `--force`), stops deadman timer/service, health, protection, and `nvidia-persistenced`, runs the injector (150 s timeout), then restarts `nvidia-persistenced` (warning only on failure), protection, health, and deadman timer. In try mode (units not enabled) these starts are transient and it never enables units. It returns 2 if injection fails (after restarting guard units) or if protection/health are not active afterwards.
- `calibrate` runs the smart per-GPU search from the uniform +100 floor: generates candidate payloads from each card's own dump (`--gpuN-dump` or auto `/etc/v100/gpuN_vbios_backup.rom`), applies steps safely with guard active/restarted as needed, runs 15 s screening probes (`--probe-seconds`, default 15) in +50 steps (`--step`) to detect plateau (<2.5 W gain, `--plateau-w`)/fault. **Every stop (plateau, thermal limit, power >105% cap anomaly, reached max) applies a 50 safety backoff (one full +50 step)** (`max(start_offset, candidate - backoff)`), as does a fault from the last safe offset; floor failure aborts. Final soak default **300 s** (`--soak-seconds`; 60 = faster/less conservative; `0` skips); soak failure backs off 50 and retries once. Other defaults: `--max-offset` 250 (explicit up to hard max 500, must be >= 100), `--start-offset` 100, `--mem-mb` 512 for probes (soak uses at least 1024). It updates `/etc/v100/undervolt.conf` with chosen per-GPU payloads/offsets and `GPU<n>_OFFSET`, leaves the chosen override applied for this boot, and never enables boot units. `--dry-run` prints the plan; `--help` lists flags. Prints `calibrate OK: GPU0=+... GPU1=+...` on success to `/var/log/bee-undervolt-calibrate-<ts>.log`.
- `persist` enables the four boot units (idempotent, no args, root), prints `persist OK: ...` on success / `persist FAILED ...` on error, and returns 0/2.
- `emergency-clear` stops deadman timer/service and health, removes `emergency.lock` if present, restores `POWER_CAP_W` on every GPU, restarts `v100-dual-protection.service` so guard `--configure` records a fresh ECC/Xid baseline (preventing persistent aggregate ECC counters from immediately re-latching), restarts health and deadman timer, verifies both are active, and returns 2 on any failure. Aggregate double-bit counters can persist until driver reload; if a real fault recurs at the lower offset, revert to stock.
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
