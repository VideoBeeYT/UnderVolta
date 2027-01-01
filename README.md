<div align="center">
<a href="https://github.com/VideoBeeYT/UnderVolta"><img src="assets/undervolta-banner.svg" alt="UnderVolta - RAM-only VFE undervolt + guard for Tesla V100 / V100S (sm_70)" width="100%"></a>
<br><br>
<a href="https://github.com/VideoBeeYT/UnderVolta/releases/tag/v0.4.0"><img src="assets/badges/version.svg" alt="Version v0.4.0"></a>
<img src="assets/badges/platform.svg" alt="Platform: V100 / V100S (sm_70)">
<img src="assets/badges/mode.svg" alt="Mode: RAM-only VFE, no flash">
<img src="assets/badges/guard.svg" alt="Guard: 100 ms ECC + deadman">
<img src="assets/badges/soak.svg" alt="Soak: 600 s default">
<img src="assets/badges/license.svg" alt="License: MIT">
<a href="https://github.com/VideoBeeYT/UnderVolta/stargazers"><img src="https://img.shields.io/github/stars/VideoBeeYT/UnderVolta?style=for-the-badge&logo=github&color=1FB6D8&labelColor=0B1622" alt="GitHub stars"></a>
</div>

> ⚡ **UnderVolta** is a RAM-only VFE undervolt and safety guard for NVIDIA Tesla V100 / V100S (`sm_70`): lower power and heat at stock clocks, **never flashes vBIOS**, no shipped firmware, reboot-safe. Part of the [BeeFast](https://github.com/VideoBeeYT/BeeFast) ecosystem.

> ⭐ **Support this project:** click **Star** and **Watch** on [VideoBeeYT/UnderVolta](https://github.com/VideoBeeYT/UnderVolta) so it ranks higher on GitHub and gets recommended to more people. That's the least you can do to support my work!

> 💡 **Easiest way to install: let an AI agent do it.** Hand [AGENTS.md](AGENTS.md) to **Codex**, **Claude Code**, or **OpenCode (DeepSeek)** and tell it to follow the playbook to install, validate, stress-test and (optionally) persist UnderVolta. It handles pre-flight checks, vBIOS payload creation, fan setup, soak/verify and recovery — far easier than doing it manually, and it refuses unsafe steps.

<div align="center">
<img src="assets/undervolta.png" alt="UnderVolta hero infographic" width="92%">
</div>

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

**Test conditions:** 2x Tesla V100-PCIE-16GB, SM clock locked at 1380 MHz, HBM 877 MHz stock, 200 W power cap, 85% fans on a Fintek F71889A motherboard controller. Only two cards and a limited number of runs; results vary by card, workload and ambient. We do not promise 20% on every job.

Power-saving numbers below are **short-load estimates** (60 s full Tensor Core screen, `stress_clock.py`), not guaranteed sustained savings. Stability is checked separately with a full hard soak (**600 s default** ? see below).

| GPU | vBIOS | Running offset | Short-load power (stock -> offset) | Short-test saving |
| --- | --- | ---: | --- | ---: |
| GPU0 | `88.00.8D.00.08` | **+200** | 113 W -> 94 W | -16.8% |
| GPU1 | `88.00.4F.00.04` | **+200** | 114 W -> 97 W | -14.9% |

The reference rig now runs **GPU0 +200 / GPU1 +200**. The old +300 values (88 W GPU0 / 91-92 W GPU1 in the same short screen) must **not** be used: GPU1 failed a sustained soak at +300 (below). GPU0 did not fail and stayed at +200; GPU1 was later tested at +200 and kept there after passing the soak.

**What failed at +300:** in a 300 s hard soak, **GPU1 failed after ~94 s** (50 s mix + ~44 s tc): Xid 172 (`LRF, Uncorrectable SRAM error in GPC 5 TPC 2`), Xid 48 uncorrectable ECC, Xid 13 Graphics Exception. The guard's 100 ms fast ECC watcher latched `emergency.lock` and halted workloads cleanly at 61 C / 186.2 W / 1380 MHz. Do not treat +300 as safe or sustained.

**300 s hard soak at final rig offsets GPU0 +200 / GPU1 +200:** `STRESS OK` (6 phases x 50 s: mix/tc/mem x2), 0 ECC/Xid/memory errors, deterministic hashes identical to stock on both GPUs (`max_temp=65.0 C`, `max_power=191.9 W`). Under this artificial 100% hard stress, temperature reached the guard's 65 C warm tier, which temporarily lowered the power cap to 130 W and restored 200 W after cooldown; this is expected guard thermal protection, not a GPU fault. Treat this as a guard-protected stability pass, not a full-200 W steady thermal benchmark.

> **Soak default: 600 s.** A V100 with add-on fans can take well over five minutes to reach steady heatsink/board temperature, and undervolt faults often show up only once the card is fully heat-soaked. The default soak is **600 s** (calibration final soak and `stress --hard` examples below). Also test a **long prefill workload and a long decode workload separately**: prefill is compute-heavy while decode is memory-heavy, and an offset that is stable in one can fail in the other.

**Uniform default +100 for every card.** GPU index says nothing about silicon
quality, so every GPU starts at the same +100 floor. A matching vBIOS does
**not** mean an offset is safe. Use smart calibration with its default full **600 s** final soak
(`sudo ./install.sh --calibrate` or `sudo bee-undervolt calibrate`) or run a full 600 s soak before persisting
or raising. `--soak-seconds 60` is available for a faster, less conservative
run. Also run a real long prefill and a real long decode workload separately
before trusting an offset.

## What it does

- Builds a per-GPU VBIOS payload **locally from your own vBIOS dump** and loads it only into the NVIDIA driver's RAM registry (`vbios=`) before adapters initialize. No modified firmware is shipped; physical flash is never written.
- Shifts the VFE voltage/frequency curve for lower voltage at stock clocks (V100 SM 1380 lock; V100S keeps its own auto/boost clocks). HBM is never changed: V100 stays 877 MHz, V100S stays ~1107 MHz.
- **Try before boot:** default install applies the RAM override for the current boot only, verifies and hard-stresses; persistent boot units stay disabled until you run `persist`. A reboot restores stock.
- Smart `calibrate` searches offsets per GPU with 15 s screening probes, stops on plateau/fault/limits, applies a 50 safety backoff (one full +50 step) on every stop, then runs a final soak (default 600 s).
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
- The uniform **+100** offset floor applies to both models, but V100S undervolt settings are **untested on our rig**: use `verify`, hard stress and `--calibrate` (600 s soak default) before persisting; start conservative and back off on any anomaly.
- Mixed V100 + V100S systems are handled **per card**: each card needs its own vBIOS dump and gets its own payload and per-GPU offset; the guard applies per-card model settings via `V100_POWER_CAP_W=200` / `V100_SM_CLOCK_LOCK=1380,1380` and `V100S_POWER_CAP_W=250` / `V100S_SM_CLOCK_LOCK=skip` (no lock; `-rgc` releases any prior lock). Reference manifest rows cover only our two V100 cards.

## Prerequisites

- Linux x86_64 with `systemd` and root/`sudo` access (the installer writes `/etc`, systemd units and the NVIDIA driver registry).
- One or more NVIDIA Tesla V100 or V100S GPUs visible to `nvidia-smi`, with ECC enabled and stock HBM clocks (never overclock HBM).
- NVIDIA driver plus the **CUDA Toolkit** with `nvcc` on `PATH` or at `/usr/local/cuda/bin/nvcc`; the installer compiles the stress/verify helper and exits 1 without `nvcc`.
- Python 3 (stdlib only) for the payload generator/CLI helpers, and `bash`.
- A **read-only full vBIOS dump for each card** (NVFlash `--save` or Linux sysfs ROM; never flash/write), or an explicit payload built from that card's own dump. No firmware is shipped in this repo.
- About 50 MB of free disk space for the repo, tools and temporary payloads.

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

If backups are at `/etc/v100/gpu0_vbios_backup.rom` and `gpu1_vbios_backup.rom`, plain `sudo ./install.sh` auto-detects them (up to `gpu3_...`). Add `--fan-discover` to map fans during install, and choose normal fan speed with `--fan-mode quiet|max|custom` (`--fan-pwm N` for custom raw PWM 0-255; default is quiet 85%). Unknown/mismatched vBIOS fails closed before any change; no payload is ever reused across firmware. On a V100S use its own dump; V100S support is untested on our rig, so treat its offsets as experimental and soak 300 s before persisting.

### 3. Or let smart calibration pick offsets automatically

```bash
sudo ./install.sh --gpu0-dump /etc/v100/gpu0_vbios_backup.rom --gpu1-dump /etc/v100/gpu1_vbios_backup.rom --calibrate
# optional: --soak-seconds 600 (default; 60 = faster, less conservative)
#           --max-offset 250 (default; explicit up to 500, must be >= 100)
# after an already-installed try: sudo bee-undervolt calibrate [--soak-seconds S] [--max-offset N]
```

Calibration starts every GPU at the uniform **+100** floor and searches per GPU
in +50 steps up to `--max-offset` (default 250, max 500). Each step generates
candidate payloads from that card's own dump and runs a 15 s guarded screening stress/verify probe. Stepping stops on a power plateau (<2.5 W gain), a
temperature safety limit or >105% cap anomaly, reaching max offset, or any
hash/ECC/Xid/temp/memory fault. **Every stop (including plateau, limits and
reached-max) applies a 50 safety backoff, one full +50 step** (`chosen =
max(+100, candidate - 50)`), so calibration never selects the exact top tested offset without margin;
a fault backs off 50 (one full step) from the last safe offset, and floor failure aborts. Final
soak default is **600 s** (`--soak-seconds`; `60` is faster/less conservative,
`0` skips); soak failure backs off 50 and retries once (still failing aborts).
It writes chosen per-GPU payloads/offsets to `/etc/v100/undervolt.conf` and
leaves the chosen RAM override applied for this boot. With defaults expect
roughly **11-13 minutes** (up to four 15 s screening probes at the default max +250 + apply/verify overhead + decisive 600 s soak); `--soak-seconds 60` takes roughly 3 minutes. Screening probes are only a quick filter; the final soak is the safety gate. Probe seconds, step,
backoff and plateau threshold are tunable in `bee-undervolt calibrate --help`.
`--calibrate` needs own dumps for every detected GPU and cannot be combined with
`--offset`/`--gpu*-offset`, `--gpuN-payload`, or `--no-apply`; boot units stay
disabled unless `--persist` is also given.

### 4. Persist only after a clean full 600 s soak

```bash
sudo bee-undervolt verify
sudo bee-undervolt stress --hard --seconds 600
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
sudo bee-undervolt stress --hard --seconds 600
sudo bee-undervolt calibrate
sudo bee-undervolt apply
sudo bee-undervolt fan           # show current mode/effective PWM
sudo bee-undervolt fan quiet     # 85% quiet default (raw PWM 217)
sudo bee-undervolt fan max       # 100% full speed for hot cards (PWM 255)
sudo bee-undervolt fan custom --pwm 230
sudo bee-undervolt persist
sudo bee-undervolt emergency-clear
sudo bee-undervolt uninstall --yes
```

| Command | Purpose |
| --- | --- |
| `status` | GPU, vBIOS, power, ECC, services, guard heartbeat, emergency lock, fan mode/effective PWM |
| `verify` | Compare TC/FP64/HBM hashes with the saved stock reference (save while stock with `--save-stock`) |
| `stress` | Hard 6-phase stress test with ECC/Xid/temperature/memory checks + final `verify` (refuses if an emergency latch is active) |
| `calibrate` | Smart per-GPU offset search from uniform +100 floor: +50 steps, 15 s screening probes, plateau/fault stop, 50 backoff (one full step) on every stop, 600 s default final soak (`--soak-seconds`), `--max-offset` default 250/max 500, `--dry-run`, `--help` |
| `apply` | Apply the RAM override now (starts guard transiently; does not enable boot persistence) |
| `fan` | Show or set normal fan mode: `quiet` 85% default (PWM 217), `max` 100% (PWM 255) for hot cards, or `custom --pwm N` (0-255); `--dry-run` previews; emergency/critical paths always force 100% |
| `persist` | Enable the four boot units after validation (`install.sh --persist` also does this after success) |
| `emergency-clear` | Clear guard latch, restore power cap, refresh guard baseline via `v100-dual-protection.service` reconfigure, restart guard + deadman |
| `uninstall` | Disable boot services; reboot restores stock |

Also `autoconfig` (used by the installer). Useful flags: `verify --save-stock` (while stock), `stress --seconds S [--mem-mb M]`, `apply --force`.

## Boot guard (opt-in via persist)

`bee-undervolt persist` (or `install.sh --persist`) enables four systemd units at boot:

- `v100-vfe-undervolt.service`: injects the configured payloads before the NVIDIA adapters initialize.
- `v100-dual-protection.service`: persistence on, ECC on, 200 W cap, SM clock lock `1380,1380`, normal fan duty from `FAN_MODE` (default `quiet` = 85%, raw PWM 217; `max` = 100%, raw PWM 255; `custom` = `FAN_PWM` 0-255) when a supported fan controller is found.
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

**Fan control:** V100 and V100S cards are passive and have **no onboard fans**. Cooling comes from **chassis/motherboard fans**; UnderVolta's auto-detect targets the Fintek F71889A (`f71882fg`) controller as on our test box, and other boards may differ. Choose normal fan speed with `FAN_MODE` in `/etc/v100/undervolt.conf` or the CLI/installer:

- `quiet` (default): 85% = raw PWM 217. Quietest comfortable baseline for normal cards.
- `max`: 100% = raw PWM 255. Recommended if your cards run hot or you stress/benchmark heavily.
- `custom`: uses raw `FAN_PWM` 0-255 (217=85%, 255=100%); `custom` + PWM 0 is allowed but not recommended because normal-operation fans stop.

```bash
sudo ./install.sh --fan-mode quiet      # default 85%
sudo ./install.sh --fan-mode max        # 100% for hot cards
sudo ./install.sh --fan-mode custom --fan-pwm 230
sudo bee-undervolt fan max              # change now (writes config, applies, restarts guard)
sudo bee-undervolt fan custom --pwm 230
sudo bee-undervolt fan                  # inspect current mode/effective PWM
```

**Safety:** emergency and critical thermal guard paths always force **100% fans (raw PWM 255)** regardless of `FAN_MODE`, and the default stays quiet 85%. Never lower fans while GPUs are hot; if cards overheat choose `max` (or a safe custom value) and verify `nvidia-smi` temperatures and `/var/log/v100-guard.log`. Motherboard/chassis fan channels cool the passive cards - run `sudo /usr/local/libexec/v100-fan-max.sh --discover` to map PWM channels to RPM sensors and persist `FAN_PATH` / `FAN_PWM_CHANNELS` (`--dry-run` preview, `--no-thermal` skips GPU warmup). On boards without controllable fans it persists `FAN_PATH=skip` cleanly and warns; use `FAN_PATH` manually or `FAN_PATH=skip` in `/etc/v100/undervolt.conf`.

### Does the guard react to corrected single-bit ECC too?

Yes. The 100 ms fast ECC watcher checks **both corrected and uncorrected** ECC counters (volatile and aggregate: device memory, register file, L1/L2), retired pages, pending retirements and ECC mode changes. **Any new count above the boot baseline trips the emergency latch, not only uncorrectable Xid events.** The guard then stops GPU compute apps, stops serving units, drops the power cap to 100 W, forces 100% fans and saves a snapshot while keeping the host up (no auto poweroff). It does **not** automatically change or roll back VFE offsets: recovery is manual ? inspect the emergency log and `nvidia-smi -q -d ECC,PAGE_RETIREMENT`, lower the offset or revert to stock, then run `sudo bee-undervolt emergency-clear` (which restarts protection to record a fresh ECC/Xid baseline). If the same fault recurs at the lower offset, uninstall and return to stock.

Config: `/etc/v100/undervolt.conf`. Logs: `/var/log/v100-vfe-undervolt.log`, `/var/log/v100-guard.log`, `/var/log/v100-emergency-latest.log`, `/var/log/bee-undervolt-stress-*.log`, `/var/log/bee-undervolt-calibrate-*.log`.

## Harder stress test

`sudo bee-undervolt stress --hard --seconds 600` runs six alternating phases on every GPU: `mix` (Tensor Core + FFMA + FP64 + ALU + HBM pattern), `tc` (compute only plus an extra voltage-droop kernel), and `mem` (HBM pattern integrity only), with a default 2 GiB HBM buffer. It checks ECC/retired pages, new Xid events, temperature, memory errors, and the guard lock every 0.5 s, records max temp/power and min SM clock, refuses to start while an emergency latch is active, fails on any fault, and ends with a deterministic hash `verify`. The default soak is **600 s** before persisting or raising offsets (our +300 GPU1 failed after ~94 s in an earlier 300 s soak). Also exercise a real long prefill workload and a long decode workload separately: prefill is compute-heavy while decode is memory-heavy, and an offset stable in one can fail in the other.

## Revert

- Try mode (not persisted): `sudo reboot` restores stock firmware.
- Persisted mode: `sudo bee-undervolt uninstall --yes` then `sudo reboot`.

The flash is never modified, so a reboot always restores stock firmware.

## Safety

- Undervolting can cause silent wrong results or uncorrectable SRAM/ECC faults. Always run `verify` and a full 600 s `stress --hard` (or longer), especially after changing offsets, plus separate long prefill and long decode workloads. Our +300 short-test result failed a 300 s soak on one card; do not treat +300 as safe or sustained.
- No modified firmware is shipped. Build payloads only from your own card's vBIOS dump; never reuse another firmware's payload. Unknown vBIOS versions are refused safely.
- A matching vBIOS does not make an offset safe, GPU index says nothing about silicon, and offsets are per card. Start new cards at the uniform +100 floor; use `calibrate --soak-seconds 600` or soak-test; back off on any anomaly. Our old +200/+300 power numbers were short tests only; GPU1 failed a 300 s soak at +300, GPU0 stayed at +200, and our rig now runs GPU0 +200 / GPU1 +200 after a fresh soak passed.
- Fans default to quiet 85% (`FAN_MODE=quiet`). If cards overheat, switch to `FAN_MODE=max` (100%) or a safe custom PWM, check `nvidia-smi` temperatures and guard logs, and never lower fans while hot. Emergency/critical guard paths always force 100% fans regardless of mode.
- Keep ECC on, the 200 W cap, and the guard/deadman enabled when persisted. Never overclock HBM.
- V100 and V100S cards are passive; keep chassis airflow. Fan auto-detect only supports Fintek F71889A (`f71882fg`); use manual `FAN_PATH` or `FAN_PATH=skip` on other boards.
- V100S: own vBIOS dump required, no V100S hardware was available on our rig, no measured V100S savings are claimed, and its undervolt settings are untested here. Never apply V100-specific assumptions to V100S (do not set HBM 877 or lock it to 1380 MHz). Verify + hard stress + calibrate with 600 s soak and back off on any anomaly before persisting.
- If anything fails, run `sudo bee-undervolt uninstall --yes` and reboot. After an emergency latch, inspect logs and use `emergency-clear`; if hardware-like Xid/ECC faults recur, revert to stock or lower the offset.

## Docs

[AGENTS.md](AGENTS.md) (agent playbook) - [docs/RECOVERY.md](docs/RECOVERY.md) (if something goes wrong: safe recovery, rescue/stock restore, verification) - [docs/TECHNICAL.md](docs/TECHNICAL.md) (mechanism, calibration, guard, validation, history note) - [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) (common errors) - [payloads/README.md](payloads/README.md) (dumping vBIOS, payload format, build tool, reference hashes, history note)

## Credits

- [xmm2333/Tesla-v100-vbios-research](https://github.com/xmm2333/Tesla-v100-vbios-research)
- [scvxzf1/v100-vbios-research](https://github.com/scvxzf1/v100-vbios-research)
- [Panchovix/nvidia-vbios-vix-editor](https://github.com/Panchovix/nvidia-vbios-vix-editor)

Not affiliated with NVIDIA. Use at your own risk. Part of the [BeeFast](https://github.com/VideoBeeYT/BeeFast) ecosystem.

## License

MIT License; see [LICENSE](LICENSE). Not legal advice.
