# AGENTS.md - UnderVolta agent installation playbook

This file is for an AI coding agent helping a user install and permanently
apply UnderVolta on a Linux server with NVIDIA Tesla V100 GPUs. Work carefully
and do not skip the safety gates.

- Repo: https://github.com/VideoBeeYT/UnderVolta
- CLI command: `bee-undervolt` (historical name; the project is UnderVolta)
- Supports V100 only (`sm_70`), Linux with systemd, NVIDIA proprietary driver.

## What this repo does

- Injects a per-GPU **RAM-only** VBIOS payload (`vbios=` registry key) that
  shifts the Volta VFE GPC voltage/frequency curve up (+200/+300 MHz-equivalent),
  giving lower power at the stock 1380 MHz SM clock.
- Never writes physical flash. `rmmod nvidia` or a reboot restores stock.
- Never changes HBM memory clock (keep 877 MHz stock).
- Installs a boot guard and deadman (`v100-dual-health.service` +
  `v100-deadman.timer`) that enforces power cap/ECC/fans, watches ECC/retired
  pages/Xid/temperature, and latches an emergency stop without powering off.
- Installs the `bee-undervolt` CLI for autoconfig, boot apply, deterministic
  hash verification, and a harder TC+FFMA+FP64+ALU+HBM stress test.

## How vBIOS versions are handled (read first)

- `install.sh` / `bee-undervolt autoconfig` auto-detects every card's PCI BDF
  and vBIOS version, then matches **each card independently** against
  `payloads/manifest.tsv` for its exact vBIOS version and requested offset
  (`GPU0` uses `--gpu0-offset`, `GPU1..3` use `--gpu1-offset`).
- Mixed/different vBIOS versions across cards are supported **only if every
  card is covered**: each card needs a matching manifest payload, or GPU0/GPU1
  can be given an explicit payload (`--gpu0-payload` / `--gpu1-payload`).
  There is no explicit-payload flag for GPU2/GPU3; those must match the manifest.
- Any unknown vBIOS version is **refused safely**: `install.sh`'s read-only
  preflight aborts before installing or changing anything, and standalone
  autoconfig exits with the config unchanged. It does not guess offsets and
  does not reuse another firmware's payload.
- UnderVolta does **not** auto-generate a VFE payload for an arbitrary unknown
  vBIOS. The user must dump their own vBIOS and generate a payload externally
  with the upstream tools (`xmm2333/Tesla-v100-vbios-research`,
  `Panchovix/nvidia-vbios-vix-editor`; see `payloads/README.md` and
  `docs/TECHNICAL.md`), then pass it with `--gpu0-payload` / `--gpu1-payload`
  or point `GPU<n>_PAYLOAD` at it.

## Hard safety rules

1. **Never** `nvflash`/flash/write the physical SPI flash. Only the RAM registry
   override (`vbios=` in `/proc/driver/nvidia/gpus/<BDF>/registry`).
2. **Never** change memory clocks (HBM stays stock 877 MHz). Do not touch
   memory OC settings.
3. Keep ECC enabled, persistence on, power limit at the configured cap
   (default 200 W), and fans at configured duty. Do not disable the guard or
   deadman permanently.
4. Match each payload to the **exact vBIOS version** of that card. If a card's
   vBIOS/offset is not in `payloads/manifest.tsv`, stop: unknown vBIOS versions
   are refused and no payload is auto-generated. Have the user dump their own
   vBIOS and generate a payload with the upstream tools, then pass it
   explicitly; never reuse another firmware's payload or guess offsets.
5. Stop GPU compute/inference first and ask the user before applying. Do not
   use `--force` to bypass a busy-GPU check unless the user explicitly agrees.
6. Do not claim success until `bee-undervolt verify` (with stock reference
   hashes recorded) and `bee-undervolt stress --hard` both pass. If `nvcc` is
   missing, install the CUDA toolkit first: the installer enables only guard +
   deadman and exits 1 without enabling/applying the undervolt. `--force`
   bypasses the nvcc gate and is not recommended for a final install.
7. If verification or stress fails, revert to stock. Undervolt faults can be
   silent wrong results, not just crashes.

## Step 1 - Clone and pre-flight checks

Run on the target Linux server:

```bash
git clone https://github.com/VideoBeeYT/UnderVolta.git
cd UnderVolta
id -u                                   # root or sudo available?
nvidia-smi --query-gpu=index,name,uuid,pci.bus_id,vbios_version,power.limit,power.draw,ecc.mode.current,clocks.current.memory --format=csv
nvidia-smi --query-compute-apps=pid,process_name,memory.used --format=csv
command -v nvcc || ls /usr/local/cuda/bin/nvcc
python3 --version; test -x /usr/bin/python3 && echo /usr/bin/python3 OK
systemctl --version | head -1
nvidia-smi -q -d ECC,PAGE_RETIREMENT
journalctl -k -b --no-pager | grep -iE 'NVRM|Xid' || true
```

- All visible GPUs must be Tesla V100 (1-4 GPUs, contiguous indices from 0);
  `autoconfig` aborts on any non-V100 or more than 4 GPUs.
- Stop inference/serving processes and confirm no compute apps are listed.
- Note any pre-existing Xid/ECC/retired-page counts. The guard records them as
  a baseline and triggers only on new faults, but pre-existing errors indicate
  hardware trouble and should be reported to the user.
- `nvcc` is required for `verify` and `stress`.

## Step 2 - Install (one command)

```bash
sudo ./install.sh
```

Recommended longer post-install stress: `sudo ./install.sh --stress-seconds 60`.

Installer options:

| Option | Meaning |
| --- | --- |
| `--gpu0-offset N` | positive VFE offset for GPU0 (default 200) |
| `--gpu1-offset N` | positive VFE offset for GPU1+ (default 300) |
| `--gpu0-payload FILE` | explicit payload for GPU0 only (own vBIOS; copied as-is) |
| `--gpu1-payload FILE` | explicit payload for GPU1 only (own vBIOS; copied as-is) |
| `--stress-seconds S` | non-negative hard stress time after apply (default 30; `0` skips stress, verify still runs) |
| `--no-apply` | install and enable boot services only; do not apply now |
| `--reset-stock-hashes` | overwrite saved stock reference hashes before apply |
| `--force` | allow applying while GPU compute processes run, and allow install/apply without nvcc verification (risky; skips stock hashes, verify and stress) |
| `--uninstall` | disable all services (delegates to `bee-undervolt uninstall --yes` when installed, then disables any remaining units and removes the modprobe block); reboot restores stock |
| `-y`, `--yes` | accepted, currently default/no-op |
| `-h`, `--help` | show options |

What `install.sh` does:

1. Verifies repo files, root, `systemctl`, `python3` (and `/usr/bin/python3`),
   `nvidia-smi`/GPU visibility, and (unless `--no-apply`/`--force`) that no GPU
   compute processes are running.
2. Runs a read-only preflight: every GPU is matched individually by detected
   vBIOS version + requested offset in `payloads/manifest.tsv` (size/SHA-256
   checked), or has an explicit payload for GPU0/GPU1. Non-V100 GPUs, more than
   4 GPUs, non-contiguous indices, non-positive offsets, unknown vBIOS, or bad
   payloads abort with exit 1 **before anything is installed or changed**.
3. Copies payloads to `/etc/v100/bee-undervolt/payloads/`, installs scripts,
   systemd units, and `/usr/local/sbin/bee-undervolt` (with a
   `/usr/local/bin/bee-undervolt` symlink).
4. Builds `/usr/local/libexec/bee-undervolt/bee_gpu_stress` with `nvcc` if
   available. If `nvcc` is missing or the build fails, it warns and continues
   with `STRESS_OK=0` (verification and stress unavailable).
5. Runs `bee-undervolt autoconfig`, which re-validates every GPU/payload/hash
   before copying matched payloads to `/etc/v100/` and atomically writing
   `/etc/v100/undervolt.conf`. Failure aborts without enabling or applying
   anything. Explicit payloads are only available for GPU0/GPU1; GPU2/GPU3 use
   manifest lookup with the GPU1 offset.
6. Enables `v100-dual-protection.service`, `v100-dual-health.service`, and
   `v100-deadman.timer` always. It enables `v100-vfe-undervolt.service` (the
   undervolt) **only** when the stress binary was built (`nvcc` worked) or
   `--force` was passed. Without `nvcc` (and without `--force`) it warns,
   leaves the undervolt service disabled, and exits 1 without applying; the
   guard/deadman remain installed and enabled.
7. With `--no-apply`: if the undervolt service is enabled, prints next steps
   and exits 0 without touching the GPUs; if not enabled, exits 1 as above.
8. Otherwise, if the stress binary exists, records stock hashes to
   `/etc/v100/bee-undervolt/stock_hashes.json` (kept if present unless
   `--reset-stock-hashes`; failure disables all boot services and exits 2).
   Then applies via `bee-undervolt apply`: pre-checks configured payload
   files, BDF entries, visible GPUs, and busy state; stops deadman/health/
   protection/`nvidia-persistenced`; runs the injector; restarts
   `nvidia-persistenced` (warning only on failure), protection, health, and
   deadman timer. The injector unloads the NVIDIA modules, blocks
   `nvidia-modeset`/`nvidia-drm`, loads `nvidia`, writes `vbios=` to each
   per-GPU registry, and runs `nvidia-smi -L`. `apply` returns nonzero if
   injection fails or protection/health are not active afterwards; the
   installer then disables all boot services and exits 2.
9. If the stress binary exists, runs `verify` and (unless
   `--stress-seconds 0`) `stress --hard --seconds S`; any failure disables all
   boot services and exits 2. Without the binary only possible with `--force`,
   verification and stress are skipped with warnings and the installer exits 0.

Notes:
- The injector only reads GPU slots `GPU0`..`GPU3` from the config.
- Without `nvcc`, re-run `sudo ./install.sh` after installing CUDA to enable
  and apply the undervolt with verification. `--force` skips the nvcc gate and
  is not recommended for a final install.
- Own payloads passed with `--gpu0-payload`/`--gpu1-payload` are not checked
  against the manifest; confirm they were built for the exact vBIOS on the card.
- `--no-apply` does not record stock hashes or verify anything; run `verify
  --save-stock` while stock, then `apply`, then `verify` and `stress`.

## Step 3 - Verify after install

```bash
sudo bee-undervolt status
sudo bee-undervolt verify
sudo bee-undervolt stress --hard --seconds 300
systemctl is-active v100-vfe-undervolt v100-dual-protection v100-dual-health v100-deadman.timer
cat /var/log/v100-vfe-undervolt.log
cat /var/log/v100-guard.log
journalctl -k -b --no-pager | grep -iE 'NVRM|Xid' || true
```

Expected:
- `status`: config path, all four units `active`, `emergency.lock: clear`,
  `guard heartbeat: armed=True` with small age, GPUs with `ecc=Enabled` and
  power limit at the configured cap, `reference hashes:` showing the stock file.
- `verify`: prints `GPU<n> ... tc=... fp64=... mem=... mem_errs=0 [compare]`
  and no `MISMATCH` lines; exit code 0. Verify also runs extra HBM integrity
  passes (reversed traversal, extra seeds, inverted pattern) without changing
  the three hash values. A `no stock reference hashes yet` warning (reference
  file missing) or `[no-reference]` means there is nothing to compare against
  (not a pass). An unreadable reference file, or a reference that exists but
  lacks this GPU's UUID, exits nonzero.
- `stress --hard`: exits 0, prints `STRESS OK (no ECC/Xid/temp/memory errors)`,
  records max temp/power and min SM clock, and writes
  `/var/log/bee-undervolt-stress-<timestamp>.log`.
- Guard log: `configured GPU0 ...`, `guard starting: ...`, `guard READY`; no
  `EMERGENCY` lines.
- No new Xid since install.

Strongly recommended boot test:

```bash
sudo reboot
# after reboot:
sudo bee-undervolt status
sudo bee-undervolt verify
sudo bee-undervolt stress --hard --seconds 300
```

This confirms the boot-time injection path works, not just the manual apply.

## Operating notes

- **Stop guard for maintenance/benchmarking**:
  ```bash
  sudo systemctl stop v100-deadman.timer v100-deadman.service v100-dual-health.service
  ```
  The deadman treats a deliberately stopped guard (`inactive`/`deactivating`)
  as safe and does not fire, but a crashed/`failed` guard unit still triggers
  it. Restart both the health service and deadman timer afterwards.
- **Clear an emergency latch**:
  ```bash
  sudo bee-undervolt emergency-clear
  ```
  This stops health/deadman, removes `/run/v100-guard/emergency.lock`, restores
  `POWER_CAP_W` on every GPU, and restarts health + deadman timer. Inspect
  `/var/log/v100-emergency-latest.log` and `/var/log/v100-guard.log` first; a
  persistent fault will latch again immediately.
- **Change offsets**: the shipped manifest only has GPU0 +200/+300 (vBIOS
  `88.00.8D.00.08`) and GPU1 +300 (vBIOS `88.00.4F.00.04`). For a manifest
  offset, run `sudo bee-undervolt autoconfig --gpu0-offset N --gpu1-offset M`
  then `sudo bee-undervolt apply`, then verify + stress. For any other offset,
  generate a payload for the exact vBIOS, copy it to `/etc/v100/`, point
  `GPU<n>_PAYLOAD` at it (or rerun `autoconfig --gpu0-payload FILE` /
  `--gpu1-payload FILE` for GPU0/GPU1), then `apply`, verify, stress. Offsets
  must be positive. Start low (+20/+35/+50) on unknown cards.
- **Config**: `/etc/v100/undervolt.conf` (template:
  `scripts/undervolt.conf.example`). Key settings include `GPU0_BDF`,
  `GPU0_PAYLOAD`, `POWER_CAP_W=200`, `POWER_SAFE_W=100`, `ECC_ENFORCE=1`,
  `SM_CLOCK_LOCK=1380,1380`, `FAN_PATH=auto`, `FAN_PWM=217`, thermal tiers
  `TEMP_WARM_C=65`, `TEMP_HOT_C=70`, `TEMP_CRIT_C=75`, `TEMP_SHUTDOWN_C=79`,
  `MEM_TEMP_SHUTDOWN_C=80`, `TEMP_RECOVER_C=60`, and `GPU_NAME_MATCH=V100`.
  Changes take effect after `bee-undervolt apply` (or reboot).
- **Revert to stock**: `sudo bee-undervolt uninstall --yes` then `sudo reboot`.
  `uninstall` disables/stops all four units and removes
  `/etc/modprobe.d/zz-v100-vfe-undervolt.conf`; it does not delete installed
  files or `/etc/v100` config/payloads.
- **Paths**: payloads `/etc/v100/bee-undervolt/payloads/`, matched payloads
  `/etc/v100/gpu*_*.bin`, stock hashes
  `/etc/v100/bee-undervolt/stock_hashes.json`, stress binary
  `/usr/local/libexec/bee-undervolt/bee_gpu_stress`, runtime state
  `/run/v100-guard/` (`heartbeat.json`, `baseline.json`, `emergency.lock`,
  `ready`).

## CLI quick reference

Run as root (`sudo`).

| Command | Behavior |
| --- | --- |
| `bee-undervolt status` | Config summary, service active state, emergency lock, heartbeat, GPU telemetry, stock hash file presence |
| `bee-undervolt verify [--save-stock]` | Runs deterministic TC/FP64/HBM verify per GPU and compares to UUID-keyed stock reference. `--save-stock` saves only if all GPUs verify and overwrites the reference (only on stock). Missing reference file warns; unreadable reference or missing per-UUID reference fails |
| `bee-undervolt stress [--hard] [--seconds S] [--mem-mb M] [--allow-busy]` | Refuses if an emergency latch is present. Default 60 s, 512 MiB, `mix` workload. `--hard` splits into 6 phases `mix,tc,mem,mix,tc,mem` (3 if under 6 s) and defaults to 2 GiB. `--mem-mb 0` or omitted selects the default; negative is rejected. Checks busy GPUs unless `--allow-busy`; monitors ECC/retired/Xid/temp/telemetry/guard-lock every 0.5 s (merges guard baseline, warns if guard inactive); kills children on fault/interrupt; ends with hash verify (exit 0 pass, 2 fail, 130 interrupted) |
| `bee-undervolt apply [--force]` | Pre-checks config/payloads/GPUs/busy; stops guard/deadman/persistenced, injects RAM override, restarts persistenced/protection/health/deadman; nonzero on failure or if guard/protection inactive |
| `bee-undervolt autoconfig [--gpu0-offset N] [--gpu1-offset M] [--gpu0-payload F] [--gpu1-payload F]` | Rewrites `/etc/v100/undervolt.conf` and copies payloads after validating all GPUs/payloads/hashes; 1-4 V100 GPUs, positive offsets, defaults GPU0 +200, GPU1+ +300 |
| `bee-undervolt emergency-clear` | Clears emergency lock, restores power cap, restarts health + deadman timer; exits 2 on any failure |
| `bee-undervolt uninstall --yes` | Disables/stops boot services, removes modprobe block; requires `--yes`; exits 2 if a unit stays active or file removal fails |

## Failure handling

| Symptom | Action |
| --- | --- |
| `autoconfig: no payload for GPU...` | Unknown vBIOS/offset refused by design; nothing was changed. Do not reuse another vBIOS payload and do not expect auto-generation. Have the user dump vBIOS and generate a payload for the exact version/offset with the upstream tools (payloads/README.md, docs/TECHNICAL.md) |
| GPU compute processes active | Stop workloads; use `install.sh --no-apply` until idle. Do not force unless the user confirms |
| `nvcc not found` / `missing ... bee_gpu_stress` | Installer installs/enables guard + deadman, does not enable/apply the undervolt, exits 1. Install CUDA toolkit matching the driver, re-run `sudo ./install.sh` (or build with `nvcc -O3 -arch=sm_70 -o /usr/local/libexec/bee-undervolt/bee_gpu_stress scripts/stress/bee_gpu_stress.cu`). `--force` skips verification (risky, not for final install) |
| `verify` says no stock reference hashes / `[no-reference]` | Reference was never recorded (file missing) or lacks this GPU UUID (hardware changed). Restore stock (uninstall + reboot), run `verify --save-stock`, then reinstall/apply and verify. Never save stock hashes while undervolted |
| `verify` says stock reference is unreadable / exits 2 without MISMATCH | Reference JSON is corrupt or GPU UUID not found alongside other UUIDs. Restore stock and re-record with `verify --save-stock` |
| `stress` says `emergency lock present` | Guard latched earlier. Inspect emergency/guard logs and ECC counters, fix or revert, then `sudo bee-undervolt emergency-clear` before stress testing |
| `apply` says `guard did not come back cleanly` | Check `systemctl status v100-dual-health v100-dual-protection`, `/var/log/v100-guard.log`, `/var/log/v100-vfe-undervolt.log`; re-run `sudo ./install.sh --no-apply` (or `sudo ./install.sh` with nvcc) to repair units/config |
| `verify` prints `MISMATCH` / hash mismatch | Silent wrong results. Run `sudo bee-undervolt uninstall --yes && sudo reboot`; report hashes, GPU, vBIOS. Do not keep the offset |
| Stress failed (ECC/Xid/temp/memory) | Guard stays in control. Do not raise offsets. Inspect `/var/log/bee-undervolt-stress-*.log`, guard logs and ECC counters; clear latch only after fixing cause, then revert or lower offset |
| `status` shows `emergency.lock: PRESENT` | Inspect `/var/log/v100-emergency-latest.log`, `/var/log/v100-guard.log`, `nvidia-smi -q -d ECC,PAGE_RETIREMENT`. If hardware fault persists, revert to stock; only then `sudo bee-undervolt emergency-clear` |
| Guard/service inactive | `systemctl status <unit> --no-pager`, `journalctl -u <unit> -b`, `/var/log/v100-guard.log`, `/var/log/v100-vfe-undervolt.log`. Re-run `sudo ./install.sh --no-apply` (with nvcc, or after installing CUDA) to repair units/config |
| Deadman does not fire after guard stop | Expected: deadman skips only when `v100-dual-health.service` is deliberately stopped (`inactive`/`deactivating`). A `failed` guard unit still triggers it. Do not rely on deadman while guard is stopped; restart health + timer together |
| Fans not at configured duty | `sudo modprobe f71882fg`; guard auto-detects `/sys/devices/platform/f71882fg.*`. Set `FAN_PATH` in the config if needed |
| `status` says config missing | `sudo ./install.sh --no-apply` (or full install) to regenerate `/etc/v100/undervolt.conf` |

More detail: `docs/TECHNICAL.md` and `docs/TROUBLESHOOTING.md`.

## Repo layout

```
install.sh                       one-command root installer/autoconfig/apply/verify/stress
scripts/bee-undervolt            CLI (installed to /usr/local/sbin, symlink /usr/local/bin)
scripts/v100-guard.py            boot guard (configuration, thermal tiers, ECC/Xid watcher)
scripts/v100-deadman.py          heartbeat deadman (skips if guard intentionally stopped)
scripts/v100-vfe-undervolt.sh    boot RAM vBIOS injector (per-GPU registry keys)
scripts/v100-fan-max.sh          fan helper
scripts/undervolt.conf.example   config template
scripts/systemd/                 protection/health/deadman service + timer units
scripts/stress/bee_gpu_stress.cu deterministic verify + hard concurrent stress binary
scripts/stress/                  legacy ladder/verify kernels and helper scripts
payloads/manifest.tsv            exact VBIOS + offset -> payload SHA-256 map
payloads/README.md               payload hashes, sizes, and VFE details
docs/TECHNICAL.md                VFE mechanism, offsets, guard, installer and validation details
docs/TROUBLESHOOTING.md          common errors and fixes
assets/undervolta.png            hero infographic
assets/v100-gpu.png              V100 illustration + what changes / what never changes
assets/install-flow.png          one-command install flow
assets/guard-flow.png            boot guard + deadman architecture
assets/stress-matrix.png         verify hashes + hard stress phases + safety envelope
scripts/make_undervolta_infographic.py  generates assets/undervolta.png
scripts/make_under_volta_assets.py      generates the four supporting visuals
LICENSE                          MIT + Anthropic/Claude exclusion
```
