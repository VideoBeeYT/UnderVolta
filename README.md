# UnderVolta

**RAM-only VFE undervolt for NVIDIA Tesla V100 (all form factors) and Tesla V100S (sm_70 GV100): lower power and heat at stock clocks, with no physical vBIOS flash writes and no shipped firmware.**

**Support this project:** Please click **Star** and **Watch** on this repository so it ranks higher on GitHub and gets recommended to more people. That's the least you can do to support my work!

![UnderVolta](assets/undervolta.png)

*Part of the upcoming BeeFast ecosystem.*

## If something goes wrong (recovery quick start)

**Don't panic: UnderVolta never flashes your GPU's SPI flash.** It only writes
a RAM override into the NVIDIA driver registry (`vbios=`); `rmmod nvidia` or a
reboot removes it and the card boots stock. Persisted mode re-applies at boot,
so disable the boot services first if you want stock back. The guard is
designed to stop work and stay up (no auto poweroff) and save a snapshot.

| Symptom | Do this first |
| --- | --- |
| GPU fault / guard latch (`emergency.lock: PRESENT`) | Read `/var/log/v100-guard.log`, `/var/log/v100-emergency-latest.log`, `nvidia-smi -q -d ECC,PAGE_RETIREMENT`; lower offset or revert if real, then `sudo bee-undervolt emergency-clear` |
| `verify` mismatch or `stress` failure | Stop; back off that card's offset or `sudo bee-undervolt uninstall --yes && sudo reboot`; never keep testing a failing offset |
| Crash/hang during stress | Reboot; the RAM override is gone (if persisted, disable the vfe service in rescue mode if it hangs again) |
| GPU fell off bus / Xid 79 / `nvidia-smi` sees no GPU | Shut down, AC-off cold power cycle 20-30 s, check power/risers/cooling; if persistent on stock, contact vendor |
| Boot/driver problems | SSH/tty or GRUB `systemd.unit=rescue.target`; disable the boot units, `rm -f /etc/modprobe.d/zz-v100-vfe-undervolt.conf`, reboot |
| Full revert to stock | `sudo bee-undervolt uninstall --yes && sudo reboot` (cold power cycle if GPU still unhealthy) |

Do **not** run `nvflash`/write the SPI flash, disable ECC to hide errors, ignore
Xid/ECC/retired-page faults, overclock HBM, or repeatedly stress a failing
offset. Full panic-free guide with exact commands and expected outputs:
[docs/RECOVERY.md](docs/RECOVERY.md).

## Measured results (our rig only)

**Test conditions:** 2x Tesla V100-PCIE-16GB, SM clock locked at 1380 MHz, HBM 877 MHz stock, 200 W power cap, 85% fans on a Fintek F71889A motherboard controller, 60 s full Tensor Core stress (`stress_clock.py` hard load for the short-test power numbers). Limited cards/runs; ambient not controlled; results vary by workload, card and ambient. We do not promise 20% on every job.

Short-test results at the old +300 setting (NOT sustained results):

| GPU | Stock | Short test at +300 | Saving |
| --- | ---: | ---: | ---: |
| GPU0 (vBIOS `88.00.8D.00.08`) | 113 W | **88 W** | **-22.1%** |
| GPU1 (vBIOS `88.00.4F.00.04`) | 114 W | **91-92 W** | **-20.2%** |

**Important live-test result:** the +300 numbers above were short tests only. In a
300 s sustained soak, **GPU1 at +300 failed after ~94 s** of hard stress (50 s
mix + ~44 s tc): Xid 172 (`LRF, Uncorrectable SRAM error in GPC 5 TPC 2`), Xid
48 uncorrectable ECC, and Xid 13 Graphics Exception. The guard's 100 ms fast ECC
watcher latched `emergency.lock` and halted workloads cleanly at 61 C / 186.2 W
/ 1380 MHz. **GPU0 did NOT fail and stayed at +200** (not backed down to +100).

The test rig now runs **per-card offsets: GPU0 +200 / GPU1 +100**. GPU1 was
backed down to +100 after its +300 failure while GPU0 stayed at +200; a fresh
300 s soak at GPU0 +200 / GPU1 +100 passed cleanly (see table below). **Do not
treat +300 as safe or sustained.**

| Test | Duration | Result on our reference rig |
| --- | ---: | --- |
| Install-time hard stress | 30 s | max temp 48 C, max power 175.7 W, min SM 1380 MHz, 0 ECC/Xid/memory errors, hashes identical to stock. **30 s install-time check only, NOT sustained temperature/power** |
| Sustained soak at old +300 | failed at ~94 s | FAILED on **GPU1 only**: Xid 172 LRF Uncorrectable SRAM error in GPC 5 TPC 2; Xid 48 uncorrectable ECC; Xid 13 Graphics Exception. Guard latched `emergency.lock`, halted workloads at 61 C / 186.2 W / 1380 MHz. GPU0 stayed at +200 without failure |
| Sustained soak at GPU0 +200 / GPU1 +100 | 300 s (6 phases x 50 s: mix/tc/mem x2) | **STRESS OK**; 0 ECC/Xid/memory errors; deterministic hashes identical to stock on both GPUs; `max_temp=65.0 C`, `max_power=210.2 W`, `min_sm=690 MHz`. 65 C hit the guard warm tier: temporary 130 W cap, restored 200 W after ~120 s cooldown; min SM 690 MHz was transient under that cap (idle/normal 1380 MHz). Reference rig persisted with GPU0 +200 / GPU1 +100 |

**Uniform default +100 for every card.** GPU index says nothing about silicon
quality, so every GPU starts at the same +100 floor. A matching vBIOS does
**not** mean an offset is safe. Use smart calibration with a full 300 s final
soak (`sudo ./install.sh --calibrate` or `sudo bee-undervolt calibrate`;
`--soak-seconds 300` is the default) or run a full 300 s soak before persisting
or raising. `--soak-seconds 60` is available for a faster, less conservative
run.

## What it does

- Builds a per-GPU VBIOS payload **locally from your own vBIOS dump** and loads it only into the NVIDIA driver's RAM registry (`vbios=`) before adapters initialize. No modified firmware is shipped; physical flash is never written.
- Shifts the VFE voltage/frequency curve for lower voltage at stock clocks (V100 SM 1380 lock; V100S keeps its own auto/boost clocks). HBM is never changed: V100 stays 877 MHz, V100S stays ~1107 MHz.
- **Try before boot:** default install applies the RAM override for the current boot only, verifies and hard-stresses; persistent boot units stay disabled until you run `persist`. A reboot restores stock.
- Smart `calibrate` searches offsets per GPU with quick ~8 s probes, stops on plateau/fault/limits, applies a 30 safety backoff on every stop, then runs a final soak (default 300 s).
- Installs the `bee-undervolt` CLI and opt-in boot guard/deadman (100 ms ECC watcher, thermal/Xid monitoring, emergency latch, no auto poweroff).

![Passive dual-slot Tesla V100 PCIe with RAM-only undervolt callouts](assets/v100-gpu.png)

## Supported GPUs: V100 and V100S

Both are Volta GV100 (`sm_70`) and use the same RAM-only VFE mechanism, with different stock specs and per-card vBIOS/profile handling:

| | Tesla V100 (all form factors) | Tesla V100S PCIe 32GB |
| --- | --- | --- |
| Memory | 16/32 GB HBM2, stock 877 MHz (never changed) | 32 GB HBM2e, stock ~1107 MHz (~1134 GB/s, never changed) |
| SM clock | guard locks 1380 MHz | NOT locked to 1380; stock boost ~1597 MHz (base 1245) |
| Power | 200 W guard cap (100 W emergency safe cap) | 250 W TDP / 250 W cap |
| Cooling | passive dual-slot, no onboard fans | passive dual-slot, no onboard fans |

- V100 behavior is as documented here (`SM 1380` lock, `200 W` cap, HBM `877 MHz`).
- V100S is **not in our reference vBIOS manifest and we have no V100S hardware on our test rig**. No measured V100S power-savings claims are made. Dump your own V100S vBIOS, check it with `--check-dump`, and build payloads locally (`tools/build_vfe_payload.py` / `--gpuN-dump` / explicit payloads). Unknown/unsupported V100S layouts still fail closed.
- The uniform **+100** offset floor applies to both models, but V100S undervolt settings are **untested on our rig**: use `verify`, hard stress and `--calibrate` (300 s soak default) before persisting; start conservative and back off on any anomaly.
- Mixed V100 + V100S systems are handled **per card**: each card needs its own vBIOS dump and gets its own payload and per-GPU offset; the guard applies per-card model settings via `V100_POWER_CAP_W=200` / `V100_SM_CLOCK_LOCK=1380,1380` and `V100S_POWER_CAP_W=250` / `V100S_SM_CLOCK_LOCK=skip` (no lock; `-rgc` releases any prior lock). Reference manifest rows cover only our two V100 cards.

## Quick start

### 1. Back up each card's own vBIOS (read-only)

Dump the full ROM read-only; never flash or write it. Two easy methods:

**NVFlash (TechPowerUp, read-only `--save`):**

```bash
sudo nvflash --list   # confirm card indices shown by NVFlash
sudo nvflash -i 0 --save /etc/v100/gpu0_vbios_backup.rom
sudo nvflash -i 1 --save /etc/v100/gpu1_vbios_backup.rom
```

Use only read-only `--save` (with `-i <index>` for multi-GPU); never use NVFlash flash/write commands.

**Linux sysfs PCI ROM (no extra tools; driver unloaded or ROM readable):**

```bash
BDF=0000:02:00.0   # from: nvidia-smi --query-gpu=index,pci.bus_id,vbios_version
echo 1 | sudo tee /sys/bus/pci/devices/$BDF/rom
sudo dd if=/sys/bus/pci/devices/$BDF/rom of=/etc/v100/gpu0_vbios_backup.rom bs=1M status=progress
echo 0 | sudo tee /sys/bus/pci/devices/$BDF/rom
```

Repeat for each GPU (GPU1 is usually `0000:03:00.0`; always use the BDF from `nvidia-smi`). The `rom` file is read-only until enabled, then write-protected again after `echo 0`. If the ROM is not readable, use NVFlash.

**Confirm the dump** (expected full sizes on our V100-PCIE-16GB refs are ~330,240 / 342,528 B; record `sha256sum`):

```bash
nvidia-smi --query-gpu=index,pci.bus_id,vbios_version --format=csv
ls -l /etc/v100/gpu*_vbios_backup.rom
sha256sum /etc/v100/gpu*_vbios_backup.rom
python3 tools/build_vfe_payload.py --check-dump /etc/v100/gpu0_vbios_backup.rom --vbios 88.00.8D.00.08
```

### 2. Try the undervolt for this boot

```bash
git clone https://github.com/VideoBeeYT/UnderVolta.git
cd UnderVolta
sudo ./install.sh --gpu0-dump /etc/v100/gpu0_vbios_backup.rom --gpu1-dump /etc/v100/gpu1_vbios_backup.rom
```

If backups are at `/etc/v100/gpu0_vbios_backup.rom` and `gpu1_vbios_backup.rom`, plain `sudo ./install.sh` auto-detects them (up to `gpu3_...`). Add `--fan-discover` to map fans during install. Unknown/mismatched vBIOS fails closed before any change; no payload is ever reused across firmware. On a V100S use its own dump; V100S support is untested on our rig, so treat its offsets as experimental and soak 300 s before persisting.

### 3. Or let smart calibration pick offsets automatically

```bash
sudo ./install.sh --gpu0-dump /etc/v100/gpu0_vbios_backup.rom --gpu1-dump /etc/v100/gpu1_vbios_backup.rom --calibrate
# optional: --soak-seconds 300 (default; 60 = faster, less conservative)
#           --max-offset 300 (default; explicit up to 500, must be >= 100)
# after an already-installed try: sudo bee-undervolt calibrate [--soak-seconds S] [--max-offset N]
```

Calibration starts every GPU at the uniform **+100** floor and searches per GPU
in +50 steps up to `--max-offset` (default 300, max 500). Each step generates
candidate payloads from that card's own dump and runs an ~8 s quick
stress/verify probe. Stepping stops on a power plateau (<2.5 W gain), a
temperature/power safety limit, reaching max offset, or any
hash/ECC/Xid/temp/memory fault. **Every stop (including plateau, limits and
reached-max) applies the 30 safety backoff** (`chosen = max(+100, candidate -
30)`), so calibration never selects the exact top tested offset without margin;
a fault backs off 30 from the last safe offset, and floor failure aborts. Final
soak default is **300 s** (`--soak-seconds`; `60` is faster/less conservative,
`0` skips); soak failure backs off 30 and retries once (still failing aborts).
It writes chosen per-GPU payloads/offsets to `/etc/v100/undervolt.conf` and
leaves the chosen RAM override applied for this boot. With defaults expect
roughly **6-8 minutes** (up to five 8 s probes + apply/verify overhead + 300 s
soak); `--soak-seconds 60` takes roughly 2-3 minutes. Probe seconds, step,
backoff and plateau threshold are tunable in `bee-undervolt calibrate --help`.
`--calibrate` needs own dumps for every detected GPU and cannot be combined with
`--offset`/`--gpu*-offset`, `--gpuN-payload`, or `--no-apply`; boot units stay
disabled unless `--persist` is also given.

### 4. Persist only after a clean full 300 s soak

```bash
sudo bee-undervolt verify
sudo bee-undervolt stress --hard --seconds 300
sudo bee-undervolt persist
# or re-run install with --persist (enables boot units only after success)
```

- Manual payload route: `python3 tools/build_vfe_payload.py --dump /path/gpu0.rom --vbios 88.00.8D.00.08 --offset 100 --output /path/gpu0_plus100.bin`, then `sudo ./install.sh --gpu0-payload ... --gpu1-payload ...`.
- Explicit offsets: `--offset N` (uniform) or `--gpu0-offset N --gpu1-offset N`; our old +200/+300 short-test values must be passed explicitly and +300 failed a sustained soak on our GPU1.
- `--no-apply` installs files/config and starts the guard transiently without applying; it cannot be combined with `--persist` or `--calibrate`. `--force` bypasses busy/nvcc gates (not recommended).

![One-command install flow](assets/install-flow.png)

## Commands

Run as root. The command is `bee-undervolt`.

```bash
sudo bee-undervolt status
sudo bee-undervolt verify
sudo bee-undervolt stress --hard --seconds 300
sudo bee-undervolt calibrate
sudo bee-undervolt apply
sudo bee-undervolt persist
sudo bee-undervolt emergency-clear
sudo bee-undervolt uninstall --yes
```

| Command | Purpose |
| --- | --- |
| `status` | GPU, vBIOS, power, ECC, services, guard heartbeat, emergency lock |
| `verify` | Compare TC/FP64/HBM hashes with the saved stock reference (save while stock with `--save-stock`) |
| `stress` | Hard 6-phase stress test with ECC/Xid/temperature/memory checks + final `verify` (refuses if an emergency latch is active) |
| `calibrate` | Smart per-GPU offset search from uniform +100 floor: +50 steps, ~8 s probes, plateau/fault stop, 30 backoff on every stop, 300 s final soak default (`--soak-seconds`, `--max-offset` default 300/max 500, `--dry-run`, `--help`) |
| `apply` | Apply the RAM override now (starts guard transiently; does not enable boot persistence) |
| `persist` | Enable the four boot units after validation (`install.sh --persist` also does this after success) |
| `emergency-clear` | Clear guard latch, restore power cap, refresh guard baseline via `v100-dual-protection.service` reconfigure, restart guard + deadman |
| `uninstall` | Disable boot services; reboot restores stock |

Also `autoconfig` (used by the installer). Useful flags: `verify --save-stock` (while stock), `stress --seconds S [--mem-mb M]`, `apply --force`.

## Boot guard (opt-in via persist)

`bee-undervolt persist` (or `install.sh --persist`) enables four systemd units at boot:

- `v100-vfe-undervolt.service`: injects the configured payloads before the NVIDIA adapters initialize.
- `v100-dual-protection.service`: persistence on, ECC on, 200 W cap, SM clock lock `1380,1380`, fan duty (default 85%, PWM 217) when a supported fan controller is found.
- `v100-dual-health.service`: guard daemon. On new ECC errors, a new retired/pending page, new `NVRM: Xid`, ECC-mode change, telemetry failure, GPU temp >= 79 C, or memory temp >= 80 C it latches `/run/v100-guard/emergency.lock`, stops GPU compute, drops the cap to 100 W, saves a snapshot, and stays up (no auto poweroff). At 65/70/75 C it caps power at 130/115/95 W until cooled; the 65 C warm tier restores 200 W after ~120 s below 60 C.
- `v100-deadman.timer`: every 5 s, invokes the emergency path if the guard is running or failed but its heartbeat is older than 60 s. Skips only when the guard was intentionally stopped.

**After an emergency latch:** inspect `/var/log/v100-emergency-latest.log`,
`/var/log/v100-guard.log` and `nvidia-smi -q -d ECC,PAGE_RETIREMENT`. Then run
`sudo bee-undervolt emergency-clear`: it removes the lock, restores the power
cap, **restarts `v100-dual-protection.service` so the guard records a fresh
ECC/Xid baseline** (otherwise persistent aggregate ECC counters can
immediately re-latch on health restart), and restarts health + deadman. If a
real hardware fault recurs, revert to stock or lower the offset. Aggregate
double-bit counters can persist until driver reload; after backing off to +100
our full 300 s stress was clean.

![Boot guard and deadman flow](assets/guard-flow.png)

**Fan control:** V100 and V100S cards are passive and have **no onboard fans**. Cooling comes from chassis/radiator fans on the motherboard. UnderVolta's fan auto-detect targets the Fintek F71889A (`f71882fg`) controller as on our test box; other boards may differ. Run `sudo /usr/local/libexec/v100-fan-max.sh --discover` to map PWM channels to RPM sensors, correlate which fans cool the GPUs, and persist `FAN_PATH` / `FAN_PWM_CHANNELS` (`--dry-run` to inspect, `--no-thermal` to skip GPU warmup). On boards without controllable fans it persists `FAN_PATH=skip` cleanly and warns; set `FAN_PATH` manually or `FAN_PATH=skip` in `/etc/v100/undervolt.conf`.

Config: `/etc/v100/undervolt.conf`. Logs: `/var/log/v100-vfe-undervolt.log`, `/var/log/v100-guard.log`, `/var/log/v100-emergency-latest.log`, `/var/log/bee-undervolt-stress-*.log`, `/var/log/bee-undervolt-calibrate-*.log`.

## Harder stress test

`sudo bee-undervolt stress --hard --seconds 300` runs six alternating phases on every GPU: `mix` (Tensor Core + FFMA + FP64 + ALU + HBM pattern), `tc` (compute only plus an extra voltage-droop kernel), and `mem` (HBM pattern integrity only), with a default 2 GiB HBM buffer. It checks ECC/retired pages, new Xid events, temperature, memory errors, and the guard lock every 0.5 s, records max temp/power and min SM clock, refuses to start while an emergency latch is active, fails on any fault, and ends with a deterministic hash `verify`. A 300 s soak is strongly recommended before persisting or raising offsets (our +300 GPU1 failed after ~94 s).

## Revert

- Try mode (not persisted): `sudo reboot` restores stock firmware.
- Persisted mode: `sudo bee-undervolt uninstall --yes` then `sudo reboot`.

The flash is never modified, so a reboot always restores stock firmware.

## Safety

- Undervolting can cause silent wrong results or uncorrectable SRAM/ECC faults. Always run `verify` and a full 300 s `stress --hard`, especially after changing offsets. Our +300 short-test result failed a 300 s soak on one card; do not treat +300 as safe or sustained.
- No modified firmware is shipped. Build payloads only from your own card's vBIOS dump; never reuse another firmware's payload. Unknown vBIOS versions are refused safely.
- A matching vBIOS does not make an offset safe, GPU index says nothing about silicon, and offsets are per card. Start new cards at the uniform +100 floor; use `calibrate --soak-seconds 300` or soak-test; back off on any anomaly. Our old +200/+300 power numbers were short tests only; GPU1 failed a 300 s soak at +300, GPU0 stayed at +200, and our rig now runs GPU0 +200 / GPU1 +100.
- Keep ECC on, the 200 W cap, and the guard/deadman enabled when persisted. Never overclock HBM.
- V100 and V100S cards are passive; keep chassis airflow. Fan auto-detect only supports Fintek F71889A (`f71882fg`); use manual `FAN_PATH` or `FAN_PATH=skip` on other boards.
- V100S: own vBIOS dump required, no V100S hardware was available on our rig, no measured V100S savings are claimed, and its undervolt settings are untested here. Never apply V100-specific assumptions to V100S (do not set HBM 877 or lock it to 1380 MHz). Verify + hard stress + calibrate with 300 s soak and back off on any anomaly before persisting.
- If anything fails, run `sudo bee-undervolt uninstall --yes` and reboot. After an emergency latch, inspect logs and use `emergency-clear`; if hardware-like Xid/ECC faults recur, revert to stock or lower the offset.

## Docs

[AGENTS.md](AGENTS.md) (agent playbook) - [docs/RECOVERY.md](docs/RECOVERY.md) (if something goes wrong: safe recovery, rescue/stock restore, verification) - [docs/TECHNICAL.md](docs/TECHNICAL.md) (mechanism, calibration, guard, validation, history note) - [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) (common errors) - [payloads/README.md](payloads/README.md) (dumping vBIOS, payload format, build tool, reference hashes, history note)

## Credits

- [xmm2333/Tesla-v100-vbios-research](https://github.com/xmm2333/Tesla-v100-vbios-research)
- [scvxzf1/v100-vbios-research](https://github.com/scvxzf1/v100-vbios-research)
- [Panchovix/nvidia-vbios-vix-editor](https://github.com/Panchovix/nvidia-vbios-vix-editor)

Not affiliated with NVIDIA. Use at your own risk. Part of the upcoming BeeFast ecosystem.

## License

MIT with an Anthropic/Claude limited exclusion (Claude may not train on or ingest the code, but may help a human user who explicitly asks for installation/use help); see [LICENSE](LICENSE). Not legal advice.
