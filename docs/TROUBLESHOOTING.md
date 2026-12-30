# Troubleshooting

Common UnderVolta problems and fixes. Run commands as root (`sudo`).

> **Something went wrong / emergency recovery?** Start with
> [RECOVERY.md](RECOVERY.md) for the calm step-by-step guide (RAM-only override
> means rebooting/unloading the driver restores stock; rescue-mode commands,
> cold power cycle, emergency-clear, full uninstall, and what not to do).
> UnderVolta never flashes the SPI flash; do not run nvflash write commands or
> disable ECC to hide errors.

## Install problems

| Symptom | Cause | Fix |
| --- | --- | --- |
| `run as root (sudo ./install.sh)` | Not root | Run `sudo ./install.sh` |
| `nvidia-smi not found` or `no NVIDIA GPU visible` | Driver not loaded/installed | Fix the NVIDIA driver, confirm `nvidia-smi -L` works, retry |
| `GPU compute processes are running` | GPU busy during install/apply | Stop inference/serving jobs, or use `--no-apply`. `--force` bypasses busy and nvcc gates (risky, not for final install) |
| `no payload` / `missing dump` / `missing payload` preflight error | No modified firmware is shipped; each card needs its own dump or payload | Save a read-only full vBIOS dump of that card (NVFlash `-i <idx> --save FILE` or Linux sysfs `/sys/bus/pci/devices/<BDF>/rom`; verify with `python3 tools/build_vfe_payload.py --check-dump FILE --vbios <ver>`) to `/etc/v100/gpuN_vbios_backup.rom`, or pass `--gpuN-dump FILE` / `--gpuN-payload FILE`. Never reuse another card's firmware payload |
| `preflight: no payload for GPU<n> VBIOS <ver> ...` | Unknown vBIOS version/offset or dump not supplied; refused safely before any change | The installer stops before installing or changing anything; autoconfig leaves config unchanged. UnderVolta does not guess offsets, reuse another firmware, or download firmware. Build a payload from that card's own dump with `tools/build_vfe_payload.py` or pass `--gpu0-payload` / `--gpu1-payload` (GPU0/GPU1) |
| `tools/build_vfe_payload.py` reports vBIOS mismatch | Dump does not belong to that card or `--vbios` is wrong | Use the exact `nvidia-smi --query-gpu=vbios_version` value of that card and a full ROM dump from that same card. Do not bypass the check |
| `build_vfe_payload.py` bad dump / unsupported layout | Dump is partial/corrupt or VFE layout unknown | Re-dump the full vBIOS read-only. For unknown layouts derive the payload externally with the upstream tools (`payloads/README.md`), never reuse another vBIOS payload |
| `GPU<n> is '...', not a supported GPU; supported: NVIDIA Tesla V100 / Tesla V100S (sm_70)` | A visible GPU is neither V100 nor V100S | UnderVolta supports Tesla V100 (all form factors) and Tesla V100S PCIe 32GB only; other GPUs (T4, P100, RTX, Quadro GV100, etc.) are refused |
| `found <N> GPUs; only 1-4 GPUs are supported` / non-contiguous indices | Unsupported GPU topology | Supported: 1-4 V100/V100S GPUs with contiguous indices starting at 0; mixed V100+V100S is supported per card |
| V100S not in manifest / no V100S reference hashes / V100S payload unsupported | V100S is not in our reference manifest and we have no V100S hardware on our test rig | Dump your own V100S vBIOS, check with `python3 tools/build_vfe_payload.py --check-dump FILE --vbios VER`, and pass `--gpuN-dump`/explicit payload. Unsupported V100S layouts fail closed. V100S undervolt settings are untested on our rig; no measured V100S savings are claimed. Uniform +100 floor, verify + hard stress + calibrate (600 s soak default), back off on any anomaly |
| Mixed V100 + V100S rig: wrong power cap or 1380 lock applied | Guard/model defaults not recognized or old config overriding model keys | Confirm `/etc/v100/undervolt.conf` has `GPU<n>_MODEL`/`GPU_MODELS` and model keys `V100_POWER_CAP_W=200`, `V100_SM_CLOCK_LOCK=1380,1380`, `V100S_POWER_CAP_W=250`, `V100S_SM_CLOCK_LOCK=skip` (or `auto`). Precedence per card: `GPU<n>_*` > `<MODEL>_*` > model default > global. Never apply V100 200 W/1380 MHz/HBM 877 assumptions to V100S; V100S runs stock boost ~1597 (base 1245), 32 GB HBM2e ~1107 MHz, 250 W, SM lock skipped |
| V100S SM clock lock behavior unclear | `V100S_SM_CLOCK_LOCK=skip` (or auto/none/off) means no `-lgc`; guard runs `-rgc` to release any prior lock and logs skipped | Expected; never lock V100S to 1380 MHz. `GPU_NAME_MATCH=V100` accepts both V100 and V100S; set `V100S` to require only V100S |
| `--offset`/`--gpu0-offset`/`--gpu1-offset must be a positive ...` | Offset is zero/negative or not an integer | Use a positive offset; default is the uniform **+100** floor for every GPU (GPU index says nothing about silicon). Pass +200/+300 explicitly only after understanding silicon variation; let `--calibrate` search offsets automatically |
| `--calibrate chooses offsets automatically; do not combine it with --offset/...` or `--calibrate ... cannot combine with --no-apply` | Invalid option combination | `--calibrate` searches offsets itself from own dumps. Remove `--offset`/`--gpu*-offset`, `--gpuN-payload`, and `--no-apply`; supply a dump for every detected GPU (`--gpuN-dump` or `/etc/v100/gpuN_vbios_backup.rom`). Run `sudo ./install.sh --calibrate [--soak-seconds S] [--max-offset N] [--persist]`, or calibrate later via `sudo bee-undervolt calibrate` |
| `--calibrate` fails immediately due missing nvcc/stress binary or missing dump | Calibration needs the stress/verify binary and own dumps for every GPU | Install CUDA toolkit (`nvcc`), re-run; `--force` cannot bypass calibrate's verification requirement. Provide own dumps for every detected GPU with `--gpuN-dump` or auto backups |
| `--soak-seconds requires --calibrate` / `--max-offset requires --calibrate` / `--max-offset must be >= 100` / above 500 | Calibration-only options used wrongly | Add `--calibrate`; use `--max-offset` between 100 and 500 (default 250) and `--soak-seconds` >= 0 (default **300**; `60` faster/less conservative; `0` skips final soak) |
| Calibration chosen offset looks lower than the last passing probe | Expected: every stop (plateau, thermal/power limit, reached max) applies the 50 safety backoff (one full +50 step) | Chosen offset = `max(+100, candidate - 50)` by default, so calibration never picks the exact top tested offset without margin. Tune with `--backoff` if desired; keep the margin for safety |
| Calibration fails or exits nonzero | No safe offset found / fault / generator or apply error during search | Do not persist. Inspect calibration output and logs; try lower `--max-offset`, verify dumps with `--check-dump`, or stay at uniform +100 and soak-test manually |
| `--check-dump` fails | Dump truncated/corrupt/unsupported or vBIOS mismatch | Re-dump that card's own full vBIOS: NVFlash read-only `sudo nvflash -i <idx> --save FILE` or Linux sysfs `/sys/bus/pci/devices/<BDF>/rom` (`echo 1 | sudo tee .../rom`, `sudo dd if=... of=backup.rom bs=1M`, `echo 0 | sudo tee .../rom`). Confirm `nvidia-smi --query-gpu=vbios_version` and dump size (~330,240/342,528 B on V100-PCIE-16GB refs; V100S dumps differ, do not assume those sizes). Never reuse another card's dump/payload; V100S needs its own dump and is untested on our rig |
| Old payload binaries from old commits | Removed from current history/tree; cached copies may persist | No firmware binaries are in current HEAD. Old unlinked commits may stay cached/reachable by commit SHA on GitHub until GitHub Support purges them (or repo is recreated); never reuse another card's firmware payload |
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
| `stress` exits with `emergency lock present` | Guard latched earlier | Inspect emergency/guard logs and ECC counters, back off/revert if needed, then `sudo bee-undervolt emergency-clear` before stress testing. It restarts `v100-dual-protection.service` to record a fresh ECC/Xid baseline (persistent aggregate ECC counters can otherwise re-latch immediately on health restart); aggregate double-bit counters can persist until driver reload |
| `stress` exits 2 with `STRESS FAILED` | New ECC error, retired page, Xid, temperature over shutdown line, telemetry failure, guard lock appearing, or memory errors | Inspect `/var/log/bee-undervolt-stress-*.log`, `/var/log/v100-guard.log`, `nvidia-smi -q -d ECC,PAGE_RETIREMENT`. Do not increase offset; revert to stock or lower it |
| `stress` refuses to start because GPUs are busy | Another process is using the GPU | Stop it, or pass `--allow-busy` only when intended |
| `POST-STRESS VERIFY FAILED` | Hashes changed after load | Same as `verify` mismatch: revert to stock and lower the offset |
| Unsure whether 48 C / 175.7 W is sustained temperature | That figure is the 30 s install-time hard stress only, NOT a sustained soak | Run a full `sudo bee-undervolt stress --hard --seconds 600` soak (or `--calibrate`, whose default soak is 600 s). Measured on our rig: sustained 300 s at old +300 FAILED on GPU1 after ~94 s (Xid 172 LRF SRAM error in GPC 5 TPC 2, Xid 48 uncorrectable ECC, Xid 13 Graphics Exception; guard latched at 61 C / 186.2 W / 1380 MHz); GPU0 did NOT fail and stayed at +200. Test rig now runs GPU0 +200 / GPU1 +200; fresh 300 s soak at that per-card setting passed: STRESS OK (mix/tc/mem x2), 0 ECC/Xid/memory errors, hashes identical to stock, `max_temp=65.0 C`, `max_power=191.9 W`, `min_sm=645 MHz` (transient under 65 C warm-tier 130 W cap restored after ~120 s; idle/normal 1380 MHz). Do not treat +300 as safe or sustained |
| Long/high-offset soak fails with Xid 172/48/13 or ECC errors | Offset too aggressive for that card's silicon; guard may have latched emergency.lock | Do not raise offset. Back down the failing card (GPU0 did not fail at +200; GPU1 failed +300 and passed a 300 s soak at +200), re-apply from your own dumps, verify `emergency-clear` is done (see below), run a full 600 s soak and persist only if clean. Our old +300 failed at ~94 s on GPU1; rig now at GPU0 +200 / GPU1 +200 (fresh 300 s soak passed: 0 errors, hashes identical, max_temp 65.0 C, max_power 191.9 W, min_sm 645 MHz transient under warm-tier cap) |

## Guard, persist and fan problems

| Symptom | Cause | Fix |
| --- | --- | --- |
| After try install, `systemctl is-enabled v100-vfe-undervolt` says `disabled` | Expected: default install is try-before-boot and does not enable persistent units | Reboot restores stock. After clean soak/reboot tests run `sudo bee-undervolt persist` or `sudo ./install.sh ... --persist` |
| `systemctl is-enabled` still disabled after `persist` | Unit enable failed or wrong unit name | `sudo bee-undervolt persist`; check `systemctl is-enabled v100-vfe-undervolt v100-dual-protection v100-dual-health v100-deadman.timer`; inspect `systemctl status` and logs |
| `status` shows `emergency.lock: PRESENT` | Guard latched on ECC/Xid/thermal/telemetry fault | Inspect `/var/log/v100-emergency-latest.log`, `/var/log/v100-guard.log`, `nvidia-smi -q -d ECC,PAGE_RETIREMENT`. Then back off/revert if needed and run `sudo bee-undervolt emergency-clear`: it removes the lock, restores the cap, **restarts `v100-dual-protection.service` so guard `--configure` records a fresh ECC/Xid baseline** (otherwise persistent aggregate ECC counters can re-latch immediately on health restart), then restarts health + deadman. Aggregate double-bit counters can persist until driver reload; after GPU1 was moved off +300 while GPU0 stayed at +200 (and later passed a 300 s soak at +200), the fresh 300 s soak at GPU0 +200 / GPU1 +200 passed (0 errors, max_temp 65.0 C, max_power 191.9 W, min_sm 645 MHz transient under warm-tier cap). If a real hardware-like fault recurs at the lower offset, revert to stock (`uninstall --yes` + reboot) |
| `emergency-clear` appears to re-latch immediately / aggregate errors persist | Persistent aggregate ECC/uncorrectable counters until driver reload, or real hardware fault | Check the emergency snapshot for Xid 172/48/13. `emergency-clear` refreshes the guard baseline via protection reconfigure, but if errors recur at a lower offset use `uninstall --yes` + reboot (driver reload) to restore stock; do not keep clearing the latch blindly |
| Power caps stuck at 100 W | Emergency latch active | Inspect the emergency log first, then `sudo bee-undervolt emergency-clear` restores `POWER_CAP_W` (200 W), refreshes the guard baseline via `v100-dual-protection.service` reconfigure, and restarts health/deadman |
| Power cap lower than 200 W during load | Guard thermal tiers (65/70/75 C -> 130/115/95 W) | Normal protection. Improve cooling/fan mapping; switch to full fans with `sudo bee-undervolt fan max` if cards run hot; cap returns to 200 W after cooling below 60 C for 120 s. At critical >= 75 C or emergency the guard forces fans to 100% (raw PWM 255) automatically |
| Cards run hot / want full fan speed | Default normal mode is quiet 85% (`FAN_MODE=quiet`, raw PWM 217); hot or heavy-load cards may need 100% | Check `nvidia-smi` temps and `/var/log/v100-guard.log`, then `sudo bee-undervolt fan max` (100% = raw PWM 255) or `sudo bee-undervolt fan custom --pwm N`; or reinstall with `--fan-mode max` / `--fan-mode custom --fan-pwm N`. Never lower fans while GPUs are hot. Emergency/critical guard paths always force 100% regardless of mode |
| Fans seem stuck at low speed / custom mode too quiet | `FAN_MODE=custom` with low `FAN_PWM`, or quiet default 85% | Run `sudo bee-undervolt fan` or `sudo bee-undervolt status` to see mode/effective PWM. `FAN_MODE=quiet` fixes 85% (217/255), `max` fixes 100% (255/255); `FAN_PWM` only applies in `custom` mode (custom 0 stops normal-operation fans and is not recommended). Set `sudo bee-undervolt fan max` for full speed; emergency/critical paths still force 255 even in custom mode |
| Guard/service `inactive` or `failed` | Unit failed to start or config missing | `systemctl status <unit> --no-pager`, `journalctl -u <unit> -b`, `cat /var/log/v100-guard.log /var/log/v100-vfe-undervolt.log`; repair with `sudo ./install.sh --no-apply` (guard transient) or full try install with nvcc |
| `status` says `config: missing` | `/etc/v100/undervolt.conf` removed | Re-run `sudo ./install.sh --no-apply` (or full try install with dumps) to regenerate it |
| Deadman does not fire after guard was stopped | Expected behavior | Deadman skips when `v100-dual-health.service` is deliberately stopped (`inactive`/`deactivating`). A crashed/`failed` guard still triggers it. Stop/start deadman timer and health together |
| Deadman fired while guard appeared down | Guard was `active`/`failed` with a stale >60 s heartbeat | Check guard logs/journal for a hang; `sudo bee-undervolt emergency-clear` after inspecting the snapshot |
| `nvidia-smi` fails after manual `systemctl restart v100-vfe-undervolt` | Injector unloads/reloads NVIDIA modules; running GPU work or display services block it | Stop GPU compute first; let `bee-undervolt apply` manage stop/start order, or reboot |
| Fans not controlled / `fans: ... skipped` / `no fan controller` | V100 and V100S cards are passive (no onboard fans); chassis/motherboard fans cool them. Auto-detect only handles motherboard Fintek F71889A (`f71882fg`) | `sudo modprobe f71882fg`; run `sudo /usr/local/libexec/v100-fan-max.sh --discover --dry-run` then `sudo /usr/local/libexec/v100-fan-max.sh --discover` to map PWM channels to the RPM sensors that cool the GPUs and persist `FAN_PATH`/`FAN_PWM_CHANNELS`. Check `/sys/devices/platform/f71882fg.*/pwm*` and `fan*_input`. On unsupported boards discovery persists `FAN_PATH=skip`; warn user and handle cooling via chassis/BIOS fan policy. Fan speed mode (`quiet`/`max`/`custom`) is separate: see rows above |
| Fan RPM does not change with duty/mode | Wrong channel/controller, `pwm*_enable` not set, fans not linked to GPU airflow, `FAN_MODE`/`FAN_PWM` setting, or `FAN_PATH`/`FAN_PWM_CHANNELS` stale | Run `sudo bee-undervolt status` (shows fan mode/effective PWM) and `sudo bee-undervolt fan max` to test full duty (100% = raw PWM 255), or `sudo bee-undervolt fan custom --pwm N`. Re-run `sudo /usr/local/libexec/v100-fan-max.sh --discover --dry-run` to inspect mapping; run without `--dry-run` to persist mapped channels (`--no-thermal` skips GPU warmup probe). Confirm mapped `fan*_input` rises with duty and PWM readback matches effective PWM (`quiet`=217, `max`=255, `custom`=`FAN_PWM`); adjust `FAN_PWM_CHANNELS`/`FAN_CHANNELS` or set `FAN_PATH=skip` if unsupported. Do not fail install for unsupported fan hardware |
| `--fan-mode` or `--fan-pwm` error | Invalid installer/CLI fan option | `--fan-mode` must be `quiet`, `max`, or `custom`; `--fan-pwm` must be an integer 0..255 (implies custom if mode omitted; ignored with warning in quiet/max; custom 0 allowed but not recommended). Invalid options are rejected before changes |
| `apply` says `guard did not come back cleanly` | Health or protection did not restart active | Check units/logs above; repair via installer, then re-run `sudo bee-undervolt apply` |

## Logs and state locations

| Path | Contents |
| --- | --- |
| `/etc/v100/undervolt.conf` | Active config (BDFs, generated payload paths, caps, thresholds, fan path/mode/FAN_PWM/channels) |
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
