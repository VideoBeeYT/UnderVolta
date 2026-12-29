# UnderVolta

**RAM-only undervolt for NVIDIA Tesla V100 (sm_70): lower power and heat at the stock 1380 MHz clock, with no physical vBIOS flash writes.**

![UnderVolta](assets/undervolta.png)

*Part of the upcoming BeeFast ecosystem.*

## Results

Two Tesla V100-PCIE-16GB cards, stock SM 1380 MHz / HBM 877 MHz, full Tensor Core + FFMA load:

| GPU | Stock | Undervolted | Saving |
| --- | ---: | ---: | ---: |
| GPU0 (vBIOS `88.00.8D.00.08`) | 113 W | **88 W** (+300) | **-22.1%** |
| GPU1 (vBIOS `88.00.4F.00.04`) | 114 W | **91-92 W** (+300) | **-20.2%** |

Tensor Core, FP64 and HBM hashes match stock; ECC and retired pages stay 0/0. Default boot setup: GPU0 +200 (94 W), GPU1 +300 (91-92 W). Details: [docs/TECHNICAL.md](docs/TECHNICAL.md).

## What it does

- Feeds the NVIDIA driver a per-GPU modified VBIOS payload from RAM (`vbios=`), shifting the VFE voltage/frequency curve for lower voltage at the same clock.
- Never writes physical flash and never touches the HBM clock (877 MHz). `rmmod nvidia` or a reboot restores stock; the boot service re-applies only while installed.
- Installs a boot guard and deadman: 100 ms ECC watcher, thermal/Xid/power monitoring, emergency latch with no auto poweroff.
- Installs the `bee-undervolt` CLI (historical command name; the project is UnderVolta) for setup, status, hashes, and stress testing.

![Passive dual-slot Tesla V100 PCIe with RAM-only undervolt callouts](assets/v100-gpu.png)

## Install (one command)

Needs Linux with systemd, Python 3, 1-4 NVIDIA Tesla V100 GPUs, a working NVIDIA driver, CUDA toolkit (`nvcc`), root, and no GPU compute jobs running.

```bash
git clone https://github.com/VideoBeeYT/UnderVolta.git
cd UnderVolta
sudo ./install.sh
```

The installer first runs a read-only preflight that matches every card against `payloads/manifest.tsv` (exact vBIOS version + requested offset, size and SHA-256 checked) before changing anything. It then installs the CLI, guard units and stress binary, enables boot services, records stock hashes, applies the undervolt now, runs `verify` plus a 30 s hard stress test, and disables all boot services automatically if any check fails. Use `--stress-seconds 60` for a longer test; `./install.sh --help` lists all options.

![One-command install flow](assets/install-flow.png)

**How vBIOS matching works:** every card's PCI BDF and vBIOS version are auto-detected, and each card is matched independently against `payloads/manifest.tsv` for its exact vBIOS version + requested offset (GPU0 uses `--gpu0-offset`, GPU1+ uses `--gpu1-offset`). Mixed vBIOS versions across cards are supported only when every card is covered: each card needs a manifest payload, or GPU0/GPU1 can receive an explicit payload (`--gpu0-payload` / `--gpu1-payload`). Unknown vBIOS versions are refused safely before anything is changed: no offset is guessed and no other firmware's payload is used. UnderVolta does **not** auto-generate payloads for unknown vBIOS; dump the card's own vBIOS and generate one with the upstream tools ([payloads/README.md](payloads/README.md)).

- **Own payloads** (vBIOS not in the manifest, GPU0/GPU1 only): `sudo ./install.sh --gpu0-payload /path/gpu0.bin --gpu1-payload /path/gpu1.bin`
- **Next boot only**: `sudo ./install.sh --no-apply`
- **No `nvcc`**: the installer installs and enables guard + deadman, but refuses to enable or apply the undervolt and exits 1. Install CUDA and re-run. `--force` overrides the busy/nvcc gates (not recommended).

## Commands

Run as root. The command is `bee-undervolt`.

```bash
sudo bee-undervolt status
sudo bee-undervolt verify
sudo bee-undervolt stress --hard --seconds 300
sudo bee-undervolt apply
sudo bee-undervolt emergency-clear
sudo bee-undervolt uninstall --yes
```

| Command | Purpose |
| --- | --- |
| `status` | GPU, vBIOS, power, ECC, services, guard heartbeat, emergency lock |
| `verify` | Compare TC/FP64/HBM hashes with the saved stock reference (save it while stock with `--save-stock`) |
| `stress` | Hard stress test with ECC/Xid/temperature/memory checks + final `verify` (refuses if an emergency latch is active) |
| `apply` | Apply the RAM override now (restarts guard/deadman around injection) |
| `emergency-clear` | Clear guard latch, restore power cap, restart guard + deadman |
| `uninstall` | Disable boot services; reboot restores stock |

Also `autoconfig` (used by the installer). Useful flags: `verify --save-stock` (while stock), `stress --seconds S [--mem-mb M]`, `apply --force`.

## Boot guard

The installer enables four systemd units:

- `v100-vfe-undervolt.service`: injects the payloads before the NVIDIA adapters initialize.
- `v100-dual-protection.service`: persistence on, ECC on, 200 W cap, SM clock lock `1380,1380`, fans 85% (PWM 217).
- `v100-dual-health.service`: guard daemon. On new ECC errors, a new retired/pending page, new `NVRM: Xid`, ECC-mode change, telemetry failure, GPU temp >= 79 C, or memory temp >= 80 C it latches `/run/v100-guard/emergency.lock`, stops GPU compute, drops the cap to 100 W, saves a snapshot, and stays up (no auto poweroff). At 65/70/75 C it caps power at 130/115/95 W until cooled.
- `v100-deadman.timer`: every 5 s, invokes the emergency path if the guard is running or failed but its heartbeat is older than 60 s. Skips only when the guard was intentionally stopped.

![Boot guard and deadman flow](assets/guard-flow.png)

Config: `/etc/v100/undervolt.conf`. Logs: `/var/log/v100-vfe-undervolt.log`, `/var/log/v100-guard.log`, `/var/log/v100-emergency-latest.log`, `/var/log/bee-undervolt-stress-*.log`.

## Harder stress test

`sudo bee-undervolt stress --hard --seconds 300` runs six alternating phases on every GPU: `mix` (Tensor Core + FFMA + FP64 + ALU + HBM pattern), `tc` (compute only plus an extra voltage-droop kernel), and `mem` (HBM pattern integrity only), with a default 2 GiB HBM buffer. It checks ECC/retired pages, new Xid events, temperature, memory errors, and the guard lock every 0.5 s, records max temp/power and min SM clock, refuses to start while an emergency latch is active, fails on any fault, and ends with a deterministic hash `verify`.

## Revert

```bash
sudo bee-undervolt uninstall --yes
sudo reboot
```

The flash is never modified, so a reboot restores stock firmware.

## Safety

- Undervolting can cause silent wrong results. Always run `verify` and `stress --hard`, especially after changing offsets.
- Only use a payload matching the card's exact vBIOS; unknown vBIOS versions are refused safely, and no payload is ever auto-generated. Generate one from your own vBIOS dump instead.
- Keep ECC on, the 200 W cap, and the guard/deadman enabled. Never overclock HBM.
- On an unknown card start low (+20/+35/+50) and step up only after clean `verify`/`stress`. If anything fails, run `sudo bee-undervolt uninstall --yes` and reboot.

## Docs

[AGENTS.md](AGENTS.md) (agent playbook) - [docs/TECHNICAL.md](docs/TECHNICAL.md) (mechanism, guard, validation, stress matrix) - [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) (common errors) - [payloads/README.md](payloads/README.md) (hashes/versions)

## Credits

- [xmm2333/Tesla-v100-vbios-research](https://github.com/xmm2333/Tesla-v100-vbios-research)
- [scvxzf1/v100-vbios-research](https://github.com/scvxzf1/v100-vbios-research)
- [Panchovix/nvidia-vbios-vix-editor](https://github.com/Panchovix/nvidia-vbios-vix-editor)

Not affiliated with NVIDIA. Use at your own risk. Part of the upcoming BeeFast ecosystem.

## License

MIT with an Anthropic/Claude exclusion; see [LICENSE](LICENSE). Not legal advice.
