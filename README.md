# UnderVolta

**RAM-only undervolt for NVIDIA Tesla V100 (sm_70): lower power and heat at the stock 1380 MHz clock, with no physical vBIOS flash writes and no shipped firmware.**

![UnderVolta](assets/undervolta.png)

*Part of the upcoming BeeFast ecosystem.*

## Results (our test cards only)

**Test conditions:** 2x Tesla V100-PCIE-16GB, SM clock locked at 1380 MHz, HBM 877 MHz stock, 200 W power cap, 85% fans on a Fintek F71889A motherboard controller, 60 s full Tensor Core stress (`stress_clock.py` hard load for the power numbers). Limited number of cards and runs; results vary by workload, card and ambient. We do not promise 20% on every job.

| GPU | Stock | Undervolted at +300 | Saving |
| --- | ---: | ---: | ---: |
| GPU0 (vBIOS `88.00.8D.00.08`) | 113 W | **88 W** | **-22.1%** |
| GPU1 (vBIOS `88.00.4F.00.04`) | 114 W | **91-92 W** | **-20.2%** |

Install-time 30 s hard stress on our rig: max temp 48 C, max power 175.7 W, min SM clock 1380 MHz, 0 ECC/Xid/memory errors, deterministic hashes identical to stock.

**Start conservative.** Recommended starting offsets are **+20 for GPU0 and +35 for GPU1+**. A matching vBIOS does **not** mean an offset is safe: cards vary in silicon quality. Soak-test (`verify` + `stress --hard --seconds 60` or `300`) before raising offsets. Our tested +200 / +300 values are for our two cards only.

## What it does

- Builds a per-GPU VBIOS payload **locally from your own vBIOS dump** and loads it only into the NVIDIA driver's RAM registry (`vbios=`) before adapters initialize. No modified firmware is shipped in this repo, and the physical flash is never written.
- Shifts the VFE voltage/frequency curve for lower voltage at the same 1380 MHz clock. HBM stays stock at 877 MHz.
- **Try before boot:** the default install applies the RAM override for the current boot only, verifies, and hard-stresses; persistent boot units stay disabled until you run `persist`. A reboot restores stock.
- Installs the `bee-undervolt` CLI and opt-in boot guard/deadman (100 ms ECC watcher, thermal/Xid monitoring, emergency latch, no auto poweroff).

![Tesla V100 showcase with UnderVolta benefits](assets/v100-gpu.png)

## Quick start (try first, persist later)

1. Back up each card's own vBIOS (full ROM dump) with your board/flash dump tool. Dump read-only; never write the flash. You can save them as `/etc/v100/gpu0_vbios_backup.rom` and `/etc/v100/gpu1_vbios_backup.rom` (auto-detected), or pass any path with `--gpu0-dump` / `--gpu1-dump`.

```bash
git clone https://github.com/VideoBeeYT/UnderVolta.git
cd UnderVolta
sudo ./install.sh --gpu0-dump /path/gpu0_vbios_backup.rom --gpu1-dump /path/gpu1_vbios_backup.rom
```

If the backups are already at `/etc/v100/gpu0_vbios_backup.rom` and `/etc/v100/gpu1_vbios_backup.rom`, plain `sudo ./install.sh` auto-detects them. Add `--fan-discover` to run the fan mapping step during install.

`install.sh` builds each card's payload from its own dump using `tools/build_vfe_payload.py`, refuses unknown/mismatched vBIOS versions safely (nothing is guessed or reused from another firmware), installs files, starts the guard transiently, records stock hashes, applies the RAM override **for this boot only**, runs `verify` plus a 30 s hard stress test, and leaves all persistent boot units disabled. Reboot restores stock.

2. Verify and soak-test before trusting or raising offsets:

```bash
sudo bee-undervolt verify
sudo bee-undervolt stress --hard --seconds 300
```

3. Make it persistent only after clean tests (or after a reboot test):

```bash
sudo bee-undervolt persist
# or re-run the installer with --persist (enables boot units only after success):
sudo ./install.sh --gpu0-dump /path/gpu0_vbios_backup.rom --gpu1-dump /path/gpu1_vbios_backup.rom --persist
```

- Prefer manual payloads? Build and pass them yourself:
  `python3 tools/build_vfe_payload.py --dump /path/gpu0_vbios_backup.rom --vbios 88.00.8D.00.08 --offset 20 --output /path/gpu0_plus20.bin`
  then `sudo ./install.sh --gpu0-payload /path/gpu0_plus20.bin --gpu1-payload /path/gpu1_plus35.bin`.
- Tested offsets on our cards (+200/+300) must be passed explicitly, e.g. `--gpu0-offset 200 --gpu1-offset 300`, after reading the silicon-variation warning.
- `--no-apply` installs files/config and starts the guard transiently without applying the undervolt; it exits 0 and cannot be combined with `--persist`.
- `--persist` enables the boot units only after a successful try; `--fan-discover` maps and persists fans during install. `--force` bypasses busy/nvcc gates (not recommended).

![One-command install flow](assets/install-flow.png)

## Commands

Run as root. The command is `bee-undervolt`.

```bash
sudo bee-undervolt status
sudo bee-undervolt verify
sudo bee-undervolt stress --hard --seconds 300
sudo bee-undervolt apply
sudo bee-undervolt persist
sudo bee-undervolt emergency-clear
sudo bee-undervolt uninstall --yes
```

| Command | Purpose |
| --- | --- |
| `status` | GPU, vBIOS, power, ECC, services, guard heartbeat, emergency lock |
| `verify` | Compare TC/FP64/HBM hashes with the saved stock reference (save it while stock with `--save-stock`) |
| `stress` | Hard 6-phase stress test with ECC/Xid/temperature/memory checks + final `verify` (refuses if an emergency latch is active) |
| `apply` | Apply the RAM override now (starts guard transiently; does not enable boot persistence) |
| `persist` | Enable the four boot units after the setting has passed validation (`install.sh --persist` also does this after success) |
| `emergency-clear` | Clear guard latch, restore power cap, restart guard + deadman |
| `uninstall` | Disable boot services; reboot restores stock |

Also `autoconfig` (used by the installer). Useful flags: `verify --save-stock` (while stock), `stress --seconds S [--mem-mb M]`, `apply --force`.

## Boot guard (opt-in via persist)

`bee-undervolt persist` (or `install.sh --persist`) enables four systemd units at boot:

- `v100-vfe-undervolt.service`: injects the configured payloads before the NVIDIA adapters initialize.
- `v100-dual-protection.service`: persistence on, ECC on, 200 W cap, SM clock lock `1380,1380`, fan duty (default 85%, PWM 217) when a supported fan controller is found.
- `v100-dual-health.service`: guard daemon. On new ECC errors, a new retired/pending page, new `NVRM: Xid`, ECC-mode change, telemetry failure, GPU temp >= 79 C, or memory temp >= 80 C it latches `/run/v100-guard/emergency.lock`, stops GPU compute, drops the cap to 100 W, saves a snapshot, and stays up (no auto poweroff). At 65/70/75 C it caps power at 130/115/95 W until cooled.
- `v100-deadman.timer`: every 5 s, invokes the emergency path if the guard is running or failed but its heartbeat is older than 60 s. Skips only when the guard was intentionally stopped.

![Boot guard and deadman flow](assets/guard-flow.png)

**Fan control:** V100 cards are passive and have **no onboard fans**. Cooling comes from chassis/radiator fans on the motherboard. UnderVolta's fan auto-detect targets the Fintek F71889A (`f71882fg`) controller as on our test box; other boards may differ. Run `sudo /usr/local/libexec/v100-fan-max.sh --discover` to map PWM channels to RPM sensors, correlate which fans cool the GPUs, and persist `FAN_PATH` / `FAN_PWM_CHANNELS` (`--dry-run` to inspect, `--no-thermal` to skip GPU warmup). On boards without controllable fans it persists `FAN_PATH=skip` cleanly and warns; set `FAN_PATH` manually or `FAN_PATH=skip` in `/etc/v100/undervolt.conf`.

Config: `/etc/v100/undervolt.conf`. Logs: `/var/log/v100-vfe-undervolt.log`, `/var/log/v100-guard.log`, `/var/log/v100-emergency-latest.log`, `/var/log/bee-undervolt-stress-*.log`.

## Harder stress test

`sudo bee-undervolt stress --hard --seconds 300` runs six alternating phases on every GPU: `mix` (Tensor Core + FFMA + FP64 + ALU + HBM pattern), `tc` (compute only plus an extra voltage-droop kernel), and `mem` (HBM pattern integrity only), with a default 2 GiB HBM buffer. It checks ECC/retired pages, new Xid events, temperature, memory errors, and the guard lock every 0.5 s, records max temp/power and min SM clock, refuses to start while an emergency latch is active, fails on any fault, and ends with a deterministic hash `verify`.

## Revert

- Try mode (not persisted): just `sudo reboot` restores stock firmware.
- Persisted mode:

```bash
sudo bee-undervolt uninstall --yes
sudo reboot
```

The flash is never modified, so a reboot always restores stock firmware.

## Safety

- Undervolting can cause silent wrong results. Always run `verify` and `stress --hard`, especially after changing offsets.
- No modified firmware is shipped. Build payloads only from your own card's vBIOS dump; never reuse another firmware's payload. Unknown vBIOS versions are refused safely.
- A matching vBIOS does not make an offset safe. Start at +20 (GPU0) / +35 (GPU1+), soak-test, and back off on any anomaly; our +200/+300 results are only for our two cards.
- Keep ECC on, the 200 W cap, and the guard/deadman enabled when persisted. Never overclock HBM.
- V100 cards are passive; keep chassis airflow. Fan auto-detect only supports Fintek F71889A (`f71882fg`); use manual `FAN_PATH` or `FAN_PATH=skip` on other boards.
- If anything fails, run `sudo bee-undervolt uninstall --yes` and reboot.

## Docs

[AGENTS.md](AGENTS.md) (agent playbook) - [docs/TECHNICAL.md](docs/TECHNICAL.md) (mechanism, guard, validation, stress matrix) - [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) (common errors) - [payloads/README.md](payloads/README.md) (payload format, build tool, reference hashes)

## Credits

- [xmm2333/Tesla-v100-vbios-research](https://github.com/xmm2333/Tesla-v100-vbios-research)
- [scvxzf1/v100-vbios-research](https://github.com/scvxzf1/v100-vbios-research)
- [Panchovix/nvidia-vbios-vix-editor](https://github.com/Panchovix/nvidia-vbios-vix-editor)

Not affiliated with NVIDIA. Use at your own risk. Part of the upcoming BeeFast ecosystem.

## License

MIT with an Anthropic/Claude exclusion; see [LICENSE](LICENSE). Not legal advice.
