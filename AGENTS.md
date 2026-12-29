# AGENTS.md — BeeUndervolt-V100 agent installation playbook

This file is for an AI coding agent (any agent: Claude, DeepSeek, Codex, etc.)
helping a user install and permanently apply BeeUndervolt-V100 on a Linux
server with NVIDIA Tesla V100 GPUs. Work carefully and do not skip the safety
gates.

## What this repo does

- Injects a per-GPU **RAM-only** VBIOS payload (`vbios=` registry key) that
  shifts the Volta VFE GPC voltage/frequency curve up (`+200/+300` MHz-equivalent)
  → lower power at stock 1380 MHz clocks.
- Never writes physical flash. Reboot or `rmmod nvidia` restores stock.
- Never changes HBM memory clock (keep 877 MHz stock; recovered HBM pages must
  not be risked).
- Installs a fail-safe guard (`v100-dual-health.service` +
  `v100-deadman.timer`) that boots with Linux, enforces power cap/ECC/fans,
  watches ECC/retired pages/Xid/temperature, and latches an emergency stop.
- Installs `bee-undervolt` CLI with autoconfig, permanent boot service,
  deterministic hash verification, and a harder concurrent TC+FP64+ALU+HBM
  integrity stress test.

## Hard safety rules

1. **Never** `nvflash`/flash/write the physical SPI flash. Only the RAM registry
   override (`vbios=` in `/proc/driver/nvidia/gpus/<BDF>/registry`).
2. **Never** change memory clocks (HBM stays stock `877 MHz`). Do not touch
   memory OC settings.
3. Keep `ECC=Enabled`, `persistence=on`, `power.limit=200 W` (or configured
   cap), fans at configured duty. Do not disable the guard permanently.
4. Match payload to the **exact vBIOS version** of each card. If a card's
   vBIOS is not in `payloads/manifest.tsv`, stop and tell the user to generate
   a payload from their own vBIOS backup; do not guess offsets or use another
   firmware's payload.
5. If GPU compute/inference is running, stop it first and ask before applying.
6. If a stress/verify step fails, **do not keep the setting**. Run
   `sudo bee-undervolt uninstall --yes` and reboot to restore stock.

## Pre-flight checks (run on the target Linux server)

```bash
id -u                                       # must be root / sudo available
nvidia-smi --query-gpu=index,name,uuid,pci.bus_id,vbios_version,power.limit,power.limit,ecc.mode.current --format=csv
nvidia-smi --query-compute-apps=pid,process_name,memory.used --format=csv
command -v nvcc || ls /usr/local/cuda/bin/nvcc
lsmod | grep nvidia
```

- Require at least one NVIDIA Tesla V100 with ECC capable/on.
- Stop inference/serving processes and wait until `nvidia-smi` shows no compute apps.
- Read `dmesg`/`journalctl -k` for existing Xid/ECC faults so you do not mistake
  pre-existing errors for new ones. Record `nvidia-smi -q -d ECC,PAGE_RETIREMENT`.
- If any GPU already has retired pages/ECC faults, note them; guard baseline
  handles pre-existing counters but do not hide hardware problems.

## Recommended one-command path

From the repository root on the server:

```bash
sudo chmod +x install.sh scripts/bee-undervolt scripts/v100-*.sh scripts/v100-*.py scripts/stress/bee_gpu_stress.cu
sudo ./install.sh --stress-seconds 60
```

`install.sh`:
1. copies scripts/units/payloads to system paths;
2. builds `/usr/local/libexec/bee-undervolt/bee_gpu_stress` (needs `nvcc`);
3. auto-detects GPU BDF/vBIOS and writes `/etc/v100/undervolt.conf` +
   `/etc/v100/gpu*_vfe_plus*.bin` (default GPU0 `+200`, GPU1+ `+300`);
4. enables `v100-vfe-undervolt.service`, `v100-dual-protection.service`,
   `v100-dual-health.service`, `v100-deadman.timer` for next boot;
5. records stock deterministic hashes (`bee-undervolt verify --save-stock`);
6. applies the RAM VBIOS override now (`bee-undervolt apply`, stopping/restarting
   guard/deadman in the right order);
7. runs post-apply `bee-undervolt verify` and `bee-undervolt stress --hard`;
8. disables the boot service automatically if verification/stress fails.

If the user wants installation for next boot only, add `--no-apply`. If the
vBIOS is not in the manifest, use your own payloads:

```bash
sudo ./install.sh --gpu0-payload /path/to/gpu0_vfe_plus300.bin --gpu1-payload /path/to/gpu1_vfe_plus300.bin
```

(For payload generation see `docs/TECHNICAL.md` and the upstream VFE tools in
the README credits. Always backup vBIOS/inforom first.)

## What to verify after install

```bash
sudo bee-undervolt status
sudo bee-undervolt verify
sudo bee-undervolt stress --hard --seconds 300
sudo systemctl status v100-vfe-undervolt v100-dual-protection v100-dual-health v100-deadman.timer --no-pager
cat /var/log/v100-vfe-undervolt.log
cat /var/log/v100-guard.log
journalctl -k -b --no-pager | grep -iE 'NVRM|Xid' || true
```

Expected:
- `status` shows payloads/matches, guard active, `emergency.lock: clear`, power
  cap at configured value, ECC enabled.
- `verify` prints matching `tc_hash`, `fp64_hash`, `mem_hash` vs stock reference.
- `stress --hard --seconds 300` alternates mixed (TC+FFMA+FP64+ALU+HBM),
  tensor-core-only and HBM-only phases; fails on any ECC/Xid/temp/memory
  mismatch.
- Guard log shows `guard READY`, configured GPUs, no `EMERGENCY` lines.

## Operating notes

- **Stopping guard for maintenance/benchmark:** stop both guard and deadman
  timer together:
  ```bash
  sudo systemctl stop v100-deadman.timer v100-deadman.service v100-dual-health.service
  ```
  Our deadman also checks that `v100-dual-health.service` is active before
  firing, but stopping the timer is still recommended. Do not change power
  caps while guard is stopped unless intended.
- **Clearing an emergency latch:**
  ```bash
  sudo bee-undervolt emergency-clear
  ```
  (removes `/run/v100-guard/emergency.lock`, restores configured power cap,
  restarts guard + deadman). Then inspect `/var/log/v100-emergency-latest.log`
  and `/var/log/v100-guard.log` before trusting the GPUs again.
- **Changing offsets:** edit `/etc/v100/undervolt.conf` or rerun
  `sudo bee-undervolt autoconfig --gpu0-offset N --gpu1-offset M` then
  `sudo bee-undervolt apply` (requires matching payload files). Then re-run
  verify + stress. Start lower (`+20/+35/+50`) on unknown cards.
- **Revert to stock:** `sudo bee-undervolt uninstall --yes` then reboot.
- **CLI commands:** `status`, `verify [--save-stock]`, `stress [--hard]
  [--seconds S] [--mem-mb M]`, `apply [--force]`, `autoconfig ...`,
  `emergency-clear`, `uninstall --yes`.

## Failure handling

- **Hash mismatch** (`verify`): immediately disable boot service and reboot
  (`sudo bee-undervolt uninstall --yes && sudo reboot`); the undervolt offset is
  too aggressive for this silicon. Report the hashes and GPU vBIOS to the user.
- **Stress failure / ECC / Xid / thermal**: leave guard in control; do not
  increase offsets; run `bee-undervolt emergency-clear`, inspect logs; revert
  to stock or lower offset one step.
- **Autoconfig says no payload for vBIOS**: stop. Do not reuse another vBIOS
  payload. Ask user for a full vBIOS backup and generate a payload with exact
  VFE base/root offsets.
- **No `nvcc`**: install CUDA toolkit matching driver, or skip apply and tell
  user verification cannot run yet.

## Repo layout quick reference

```
install.sh              one-command root installer/autoconfig/apply/verify/stress
scripts/bee-undervolt   installed CLI (/usr/local/sbin/bee-undervolt)
scripts/v100-guard.py   boot guard (ECC/Xid/thermal + 100ms ECC watcher)
scripts/v100-deadman.py heartbeat deadman (skips if guard intentionally stopped)
scripts/v100-vfe-undervolt.sh  boot RAM vBIOS injector (per-GPU registry keys)
scripts/undervolt.conf.example config template
scripts/systemd/        guard/protection/deadman units
scripts/stress/bee_gpu_stress.cu  deterministic verify + hard concurrent stress
payloads/manifest.tsv   exact VBIOS -> payload SHA256 map
docs/TECHNICAL.md       VFE mechanism, offsets, guard and validation details
```
