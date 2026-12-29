# Troubleshooting

Common UnderVolta problems and fixes. Run commands as root (`sudo`).

## Install problems

| Symptom | Cause | Fix |
| --- | --- | --- |
| `run as root (sudo ./install.sh)` | Not root | Run `sudo ./install.sh` |
| `nvidia-smi not found` or `no NVIDIA GPU visible` | Driver not loaded/installed | Fix the NVIDIA driver, confirm `nvidia-smi -L` works, retry |
| `GPU compute processes are running` | GPU busy during install/apply | Stop inference/serving jobs, or use `sudo ./install.sh --no-apply`. `--force` bypasses the busy check but also bypasses the nvcc verification gate (risky, not for final install) |
| `preflight: no payload for GPU<n> VBIOS <ver> requested offset +<N>` or `autoconfig: no payload ...` | Unknown vBIOS version or offset; refused safely | The installer stops before installing/changing anything (autoconfig leaves the config unchanged and copies nothing). UnderVolta does not guess, reuse another firmware's payload, or auto-generate one. Dump the card's own vBIOS and generate a payload for the exact version/offset with the upstream tools (payloads/README.md), then pass it with `--gpu0-payload` / `--gpu1-payload` (GPU0/GPU1) or add a manifest entry |
| `preflight: GPU<n> is '...', not a Tesla V100` | A visible GPU is not a V100 | UnderVolta supports Tesla V100 (`sm_70`) only; mixed non-V100 hosts are refused |
| `preflight: found <N> GPUs; only 1-4 GPUs are supported` / non-contiguous indices | Unsupported GPU topology | Supported: 1-4 V100 GPUs with contiguous indices starting at 0 |
| `preflight: SHA256 mismatch for ...` / `autoconfig: SHA256 mismatch for ...` | Payload file is corrupted or was modified | Re-clone the repo or verify the payload hash against `payloads/manifest.tsv`; nothing is applied on mismatch |
| `--gpu0-offset must be a positive ...` | Offset is zero/negative or not an integer | Use a positive offset (defaults GPU0 +200, GPU1+ +300) |
| `systemd (systemctl) not found` or `python3 not found` / `/usr/bin/python3 not found` | Missing prerequisite | Install systemd / Python 3 (the guard units call `/usr/bin/python3`) and retry |
| `nvcc not found` warning and exit 1 | CUDA toolkit missing | Installer installs and enables guard + deadman, but does **not** enable or apply the undervolt and exits 1. Install a CUDA toolkit matching the driver and re-run `sudo ./install.sh` on stock firmware. `--force` bypasses the nvcc gate but skips stock hashes/verify/stress (not recommended) |
| `bee_gpu_stress build failed` | Compiler or CUDA mismatch | Read `/var/log/bee-undervolt-build.log`; compile with `nvcc -O3 -arch=sm_70 -o /usr/local/libexec/bee-undervolt/bee_gpu_stress scripts/stress/bee_gpu_stress.cu`, then re-run `sudo ./install.sh` |
| `missing ... bee_gpu_stress` | Binary was not built | Install CUDA toolkit and re-run `sudo ./install.sh` (or build it as above) |

## Verification and stress problems

| Symptom | Cause | Fix |
| --- | --- | --- |
| `verify` prints `no stock reference hashes yet` or `[no-reference]` | Stock reference was never saved (file missing) | Do not treat this as a pass. Restore stock (`sudo bee-undervolt uninstall --yes && sudo reboot`), then `sudo bee-undervolt verify --save-stock`, reinstall/apply, and verify again. Never save reference hashes while undervolted |
| `verify` prints `stock reference ... is unreadable` or `no stock reference for GPU<n> uuid ...` | Reference JSON is corrupt, or the GPU UUID is missing while other UUIDs exist | Restore stock and re-record with `sudo bee-undervolt verify --save-stock`, then reinstall/apply and verify |
| `verify` prints `MISMATCH` or exits 2 | Silent arithmetic/memory error at this offset | Treat the offset as unstable: `sudo bee-undervolt uninstall --yes && sudo reboot`. Report the hashes, GPU and vBIOS. Try a lower offset or a different payload only after restoring stock |
| `stress` exits with `emergency lock present` | Guard latched earlier | Inspect emergency/guard logs and ECC counters, fix or revert, then `sudo bee-undervolt emergency-clear` before stress testing |
| `stress` exits 2 with `STRESS FAILED` | New ECC error, retired page, Xid, temperature over the shutdown line, telemetry failure, guard lock appearing, or memory errors | Inspect `/var/log/bee-undervolt-stress-*.log`, `/var/log/v100-guard.log` and `nvidia-smi -q -d ECC,PAGE_RETIREMENT`. Do not increase the offset; revert to stock or lower it |
| `stress` refuses to start because GPUs are busy | Another process is using the GPU | Stop it, or pass `--allow-busy` only when intended |
| `POST-STRESS VERIFY FAILED` | Hashes changed after load | Same as `verify` mismatch: revert to stock and lower the offset |
| `verify`/`stress` says root required or cannot write log | Not root | Run with `sudo` |

## Guard and emergency problems

| Symptom | Cause | Fix |
| --- | --- | --- |
| `status` shows `emergency.lock: PRESENT` | Guard latched on ECC/Xid/thermal/telemetry fault | Inspect `/var/log/v100-emergency-latest.log`, `/var/log/v100-guard.log` and `nvidia-smi -q -d ECC,PAGE_RETIREMENT`. If a real hardware fault persists, revert to stock; do not clear blindly. After the cause is fixed run `sudo bee-undervolt emergency-clear` |
| Power caps stuck at 100 W | Emergency latch active | `sudo bee-undervolt emergency-clear` restores the configured `POWER_CAP_W` (200 W) and restarts guard/deadman. Check the emergency log first |
| Power cap lower than 200 W during load | Guard thermal tiers (65/70/75 C -> 130/115/95 W) | Normal protection. Improve cooling/fan airflow; the cap returns to 200 W after cooling below 60 C for 120 s |
| Guard/service shows `inactive` or `failed` | Unit failed to start or config missing | `systemctl status <unit> --no-pager`, `journalctl -u <unit> -b`, `cat /var/log/v100-guard.log /var/log/v100-vfe-undervolt.log`; repair with `sudo ./install.sh --no-apply` (with nvcc, or after installing CUDA; without nvcc it repairs guard/deadman but exits 1 without enabling the undervolt) |
| `status` says `config: missing` | `/etc/v100/undervolt.conf` was removed | Re-run `sudo ./install.sh` (or `--no-apply` with nvcc) to regenerate it |
| `status` shows `v100-vfe-undervolt.service inactive` right after install | Installer ran without `nvcc` (and without `--force`), so the undervolt was not enabled/applied by design | Install the CUDA toolkit and re-run `sudo ./install.sh`; guard + deadman are already installed |
| Deadman does not fire after guard was stopped | Expected behavior | Deadman deliberately does nothing when `v100-dual-health.service` is stopped (`inactive`/`deactivating`), so maintenance/benchmarks do not latch 100 W caps. A crashed/`failed` guard unit **does** still trigger the deadman. Stop/start deadman timer and health service together |
| Deadman fired while guard appeared down | Guard was `active`/`failed` with a stale >60 s heartbeat | Check guard logs/journal for a hang; `sudo bee-undervolt emergency-clear` after inspecting the snapshot |
| `nvidia-smi` fails after manual `systemctl restart v100-vfe-undervolt` | Injector unloads/reloads NVIDIA modules; running GPU work or display services block it | Stop GPU compute first; let `bee-undervolt apply` manage the stop/start order, or reboot |
| Fans not spinning up / `fans: ... n/a` | Fintek `f71882fg` driver not loaded, auto-detect failed, or fan control disabled | Check `FAN_PATH` in `/etc/v100/undervolt.conf` (`none`/`skip`/`off` disables fan control). Otherwise `sudo modprobe f71882fg`, check `/sys/devices/platform/f71882fg.*/pwm1`, set explicit `FAN_PATH` and `FAN_PWM` |
| `apply` says `guard did not come back cleanly` | Health or protection did not restart active | Check the units/logs above; repair via the installer, then re-run `sudo bee-undervolt apply` |

## Logs and state locations

| Path | Contents |
| --- | --- |
| `/etc/v100/undervolt.conf` | Active config (BDFs, payload paths, caps, thresholds) |
| `/etc/v100/bee-undervolt/stock_hashes.json` | Stock reference hashes keyed by GPU UUID |
| `/etc/v100/bee-undervolt/payloads/` | Installed copy of repo payloads + manifest |
| `/usr/local/libexec/bee-undervolt/bee_gpu_stress` | Compiled verify/stress binary |
| `/run/v100-guard/heartbeat.json` | Guard heartbeat (`armed`, `ts`, per-GPU telemetry) |
| `/run/v100-guard/baseline.json` | Guard baseline counters |
| `/run/v100-guard/emergency.lock` | Present while an emergency latch is active |
| `/var/log/v100-vfe-undervolt.log` | Boot/apply injector log |
| `/var/log/v100-guard.log` | Guard log |
| `/var/log/v100-emergency-latest.log` | Latest emergency diagnostic snapshot |
| `/var/log/v100-emergency-<timestamp>.log` | Archived emergency snapshots |
| `/var/log/bee-undervolt-stress-<timestamp>.log` | Stress run logs |
| `/var/log/bee-undervolt-build.log` | `bee_gpu_stress` compiler output |

## Full reset to stock

```bash
sudo bee-undervolt uninstall --yes
sudo reboot
```

`sudo ./install.sh --uninstall` does the same service shutdown from the repo.
The physical vBIOS flash is never modified, so a reboot always returns the cards
to stock firmware. Re-run `sudo ./install.sh` to reinstall.
