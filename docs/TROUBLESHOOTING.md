# Troubleshooting

Common UnderVolta problems and fixes. Run commands as root (`sudo`).

## Install problems

| Symptom | Cause | Fix |
| --- | --- | --- |
| `run as root (sudo ./install.sh)` | Not root | Run `sudo ./install.sh` |
| `nvidia-smi not found` or `no NVIDIA GPU visible` | Driver not loaded/installed | Fix the NVIDIA driver, confirm `nvidia-smi -L` works, retry |
| `GPU compute processes are running` | GPU busy during install/apply | Stop inference/serving jobs, or use `--no-apply`. `--force` bypasses busy and nvcc gates (risky, not for final install) |
| `no payload` / `missing dump` / `missing payload` preflight error | No modified firmware is shipped; each card needs its own dump or payload | Save a read-only full vBIOS dump of that card to `/etc/v100/gpu0_vbios_backup.rom` / `gpu1_vbios_backup.rom`, or pass `--gpu0-dump FILE` / `--gpu1-dump FILE`. Never reuse another card's firmware payload |
| `preflight: no payload for GPU<n> VBIOS <ver> ...` | Unknown vBIOS version/offset or dump not supplied; refused safely before any change | The installer stops before installing or changing anything; autoconfig leaves config unchanged. UnderVolta does not guess offsets, reuse another firmware, or download firmware. Build a payload from that card's own dump with `tools/build_vfe_payload.py` or pass `--gpu0-payload` / `--gpu1-payload` (GPU0/GPU1) |
| `tools/build_vfe_payload.py` reports vBIOS mismatch | Dump does not belong to that card or `--vbios` is wrong | Use the exact `nvidia-smi --query-gpu=vbios_version` value of that card and a full ROM dump from that same card. Do not bypass the check |
| `build_vfe_payload.py` bad dump / unsupported layout | Dump is partial/corrupt or VFE layout unknown | Re-dump the full vBIOS read-only. For unknown layouts derive the payload externally with the upstream tools (`payloads/README.md`), never reuse another vBIOS payload |
| `preflight: GPU<n> is '...', not a Tesla V100` | A visible GPU is not a V100 | UnderVolta supports Tesla V100 (`sm_70`) only; mixed non-V100 hosts are refused |
| `found <N> GPUs; only 1-4 GPUs are supported` / non-contiguous indices | Unsupported GPU topology | Supported: 1-4 V100 GPUs with contiguous indices starting at 0 |
| `--gpu0-offset must be a positive ...` | Offset is zero/negative or not an integer | Use a positive offset; conservative defaults are `+20` GPU0 / `+35` GPU1+. Pass `+200/+300` explicitly only after understanding silicon variation |
| `--no-apply` with `--persist` rejected | Invalid combination | Try first (no-apply cannot persist), validate, then `sudo bee-undervolt persist` or rerun with `--persist` |
| `systemd (systemctl) not found` or `python3 not found` / `/usr/bin/python3 not found` | Missing prerequisite | Install systemd / Python 3 (guard units call `/usr/bin/python3`) and retry |
| `nvcc not found` warning and exit 1 | CUDA toolkit missing | Installer installs files and starts the guard transiently, but does **not** apply the undervolt, does not enable boot units, and exits 1. Install a CUDA toolkit matching the driver and re-run `sudo ./install.sh ...`. `--force` skips verification (not recommended) |
| `bee_gpu_stress build failed` | Compiler or CUDA mismatch | Read `/var/log/bee-undervolt-build.log`; compile with `nvcc -O3 -arch=sm_70 -o /usr/local/libexec/bee-undervolt/bee_gpu_stress scripts/stress/bee_gpu_stress.cu`, then re-run `sudo ./install.sh ...` |
| `missing ... bee_gpu_stress` | Binary was not built | Install CUDA toolkit and re-run `sudo ./install.sh ...` (or build it as above) |

## Verification and stress problems

| Symptom | Cause | Fix |
| --- | --- | --- |
| `verify` prints `no stock reference hashes yet` or `[no-reference]` | Stock reference was never saved (file missing) | Do not treat this as a pass. Try mode: reboot to stock, then `sudo bee-undervolt verify --save-stock`; or rerun the try install (it records stock hashes before applying). Never save reference hashes while undervolted |
| `verify` prints `stock reference ... is unreadable` or `no stock reference for GPU<n> uuid ...` | Reference JSON corrupt, or GPU UUID missing while others exist | Restore stock and re-record with `sudo bee-undervolt verify --save-stock`, then rerun the try install and verify |
| `verify` prints `MISMATCH` or exits 2 | Silent arithmetic/memory error at this offset | Treat the offset as unstable: do not persist. `sudo bee-undervolt uninstall --yes && sudo reboot` if persisted; report hashes/GPU/vBIOS. Try a lower offset only after restoring stock |
| `verify`/`stress` says root required or cannot write log | Not root | Run with `sudo` |
| `stress` exits with `emergency lock present` | Guard latched earlier | Inspect emergency/guard logs and ECC counters, fix or revert, then `sudo bee-undervolt emergency-clear` before stress testing |
| `stress` exits 2 with `STRESS FAILED` | New ECC error, retired page, Xid, temperature over shutdown line, telemetry failure, guard lock appearing, or memory errors | Inspect `/var/log/bee-undervolt-stress-*.log`, `/var/log/v100-guard.log`, `nvidia-smi -q -d ECC,PAGE_RETIREMENT`. Do not increase offset; revert to stock or lower it |
| `stress` refuses to start because GPUs are busy | Another process is using the GPU | Stop it, or pass `--allow-busy` only when intended |
| `POST-STRESS VERIFY FAILED` | Hashes changed after load | Same as `verify` mismatch: revert to stock and lower the offset |

## Guard, persist and fan problems

| Symptom | Cause | Fix |
| --- | --- | --- |
| After try install, `systemctl is-enabled v100-vfe-undervolt` says `disabled` | Expected: default install is try-before-boot and does not enable persistent units | Reboot restores stock. After clean soak/reboot tests run `sudo bee-undervolt persist` or `sudo ./install.sh ... --persist` |
| `systemctl is-enabled` still disabled after `persist` | Unit enable failed or wrong unit name | `sudo bee-undervolt persist`; check `systemctl is-enabled v100-vfe-undervolt v100-dual-protection v100-dual-health v100-deadman.timer`; inspect `systemctl status` and logs |
| `status` shows `emergency.lock: PRESENT` | Guard latched on ECC/Xid/thermal/telemetry fault | Inspect `/var/log/v100-emergency-latest.log`, `/var/log/v100-guard.log`, `nvidia-smi -q -d ECC,PAGE_RETIREMENT`. If a real hardware fault persists, revert to stock; do not clear blindly. After fixing cause run `sudo bee-undervolt emergency-clear` |
| Power caps stuck at 100 W | Emergency latch active | `sudo bee-undervolt emergency-clear` restores `POWER_CAP_W` (200 W) and restarts guard/deadman. Check the emergency log first |
| Power cap lower than 200 W during load | Guard thermal tiers (65/70/75 C -> 130/115/95 W) | Normal protection. Improve cooling/fan mapping; cap returns to 200 W after cooling below 60 C for 120 s |
| Guard/service `inactive` or `failed` | Unit failed to start or config missing | `systemctl status <unit> --no-pager`, `journalctl -u <unit> -b`, `cat /var/log/v100-guard.log /var/log/v100-vfe-undervolt.log`; repair with `sudo ./install.sh --no-apply` (guard transient) or full try install with nvcc |
| `status` says `config: missing` | `/etc/v100/undervolt.conf` removed | Re-run `sudo ./install.sh --no-apply` (or full try install with dumps) to regenerate it |
| Deadman does not fire after guard was stopped | Expected behavior | Deadman skips when `v100-dual-health.service` is deliberately stopped (`inactive`/`deactivating`). A crashed/`failed` guard still triggers it. Stop/start deadman timer and health together |
| Deadman fired while guard appeared down | Guard was `active`/`failed` with a stale >60 s heartbeat | Check guard logs/journal for a hang; `sudo bee-undervolt emergency-clear` after inspecting the snapshot |
| `nvidia-smi` fails after manual `systemctl restart v100-vfe-undervolt` | Injector unloads/reloads NVIDIA modules; running GPU work or display services block it | Stop GPU compute first; let `bee-undervolt apply` manage stop/start order, or reboot |
| Fans not controlled / `fans: ... skipped` / `no fan controller` | V100 cards are passive (no onboard fans). Auto-detect only handles motherboard Fintek F71889A (`f71882fg`) | `sudo modprobe f71882fg`; run `sudo /usr/local/libexec/v100-fan-max.sh --discover --dry-run` then `sudo /usr/local/libexec/v100-fan-max.sh --discover` to map PWM channels to the RPM sensors that cool the GPUs and persist `FAN_PATH`/`FAN_PWM_CHANNELS`. Check `/sys/devices/platform/f71882fg.*/pwm*` and `fan*_input`. On unsupported boards discovery persists `FAN_PATH=skip`; warn user and handle cooling via chassis/BIOS fan policy |
| Fan RPM does not change with duty | Wrong channel/controller, `pwm*_enable` not set, fans not linked to GPU airflow, or `FAN_PATH`/`FAN_PWM_CHANNELS` stale | Re-run `sudo /usr/local/libexec/v100-fan-max.sh --discover --dry-run` to inspect mapping; run without `--dry-run` to persist mapped channels (or use `--no-thermal` to skip the GPU warmup probe). Confirm mapped `fan*_input` rises with duty and PWM readback matches `FAN_PWM`; adjust `FAN_PWM_CHANNELS`/`FAN_CHANNELS` or set `FAN_PATH=skip` if unsupported. Do not fail install for unsupported fan hardware |
| `apply` says `guard did not come back cleanly` | Health or protection did not restart active | Check units/logs above; repair via installer, then re-run `sudo bee-undervolt apply` |

## Logs and state locations

| Path | Contents |
| --- | --- |
| `/etc/v100/undervolt.conf` | Active config (BDFs, generated payload paths, caps, thresholds, fan path/duty) |
| `/etc/v100/gpu0_vbios_backup.rom`, `gpu1_vbios_backup.rom` | Optional auto-detected full vBIOS dumps from your own cards |
| `/etc/v100/gpu*_*.bin` | Payloads generated locally from your own vBIOS dumps (never shipped) |
| `/etc/v100/bee-undervolt/stock_hashes.json` | Stock reference hashes keyed by GPU UUID |
| `/etc/v100/bee-undervolt/payloads/` | Installed repo payload metadata/docs (no firmware binaries) |
| `/usr/local/libexec/bee-undervolt/bee_gpu_stress` | Compiled verify/stress binary |
| `/run/v100-guard/heartbeat.json` | Guard heartbeat (`armed`, `ts`, per-GPU telemetry, fan state) |
| `/run/v100-guard/baseline.json` | Guard baseline counters |
| `/run/v100-guard/emergency.lock` | Present while an emergency latch is active |
| `/var/log/v100-vfe-undervolt.log` | Boot/apply injector log |
| `/var/log/v100-guard.log` | Guard log (includes configured GPUs, fan controller status, skips) |
| `/var/log/v100-emergency-latest.log` | Latest emergency diagnostic snapshot |
| `/var/log/v100-emergency-<timestamp>.log` | Archived emergency snapshots |
| `/var/log/bee-undervolt-stress-<timestamp>.log` | Stress run logs |
| `/var/log/bee-undervolt-build.log` | `bee_gpu_stress` compiler output |

## Revert to stock

- Try mode (default, not persisted): simply `sudo reboot`.
- Persisted mode:

```bash
sudo bee-undervolt uninstall --yes
sudo reboot
```

`sudo ./install.sh --uninstall` does the same service shutdown from the repo.
The physical vBIOS flash is never modified, so a reboot always returns the cards
to stock firmware. Re-run `sudo ./install.sh ...` to try again.
