# UnderVolta

**RAM-only undervolt for Tesla V100 (sm_70): lower power and heat at the stock 1380 MHz clock, with no physical vBIOS flash writes.**

![UnderVolta](assets/undervolta.png)

## Results

Measured on two Tesla V100-PCIE-16GB cards at stock SM 1380 MHz / HBM 877 MHz under full tensor-core + FFMA stress:

| GPU | Stock power | Undervolted | Saving |
| --- | ---: | ---: | ---: |
| GPU0 (vBIOS `88.00.8D.00.08`) | 113 W | **88 W** (+300) | **-22.1%** |
| GPU1 (vBIOS `88.00.4F.00.04`) | 114 W | **91-92 W** (+300) | **-20.2%** |

FFMA/MMA result hashes match stock. ECC and retired-page counters stay at 0/0. The default boot service uses GPU0 +200 / GPU1 +300 for extra margin.

## What it does

- Injects a modified VBIOS payload into the NVIDIA driver's RAM registry (`vbios=`), shifting the VFE voltage/frequency curve for lower voltage at the same clock.
- Never writes the physical flash. Reboot or `rmmod nvidia` restores stock.
- Never changes HBM clock (stays stock 877 MHz).
- Installs a boot guard with ECC/Xid/thermal monitoring, ECC watchdog, and a deadman timer.
- Installs a CLI for auto-config, permanent boot apply, hash verification, and a harder stress test.

## Install (one command)

On Linux with NVIDIA driver working and `nvcc` available (no GPU compute jobs running):

```bash
git clone https://github.com/VideoBeeYT/UnderVolta.git
cd UnderVolta
chmod +x install.sh scripts/bee-undervolt scripts/v100-*.sh
sudo ./install.sh
```

`install.sh` automatically:

1. Detects each V100, its PCI address, and vBIOS version.
2. Matches the correct payload from `payloads/manifest.tsv` and copies it to `/etc/v100/`.
3. Installs the boot injector, guard, deadman, CLI, and systemd units.
4. Builds the stress/verify binary.
5. Enables permanent boot services.
6. Saves stock deterministic hashes.
7. Applies the RAM undervolt now.
8. Verifies hashes before/after and runs a hard 30 s stress test.
9. Disables the boot service automatically if verification or stress fails.

No matching vBIOS in the manifest? Use your own payloads:

```bash
sudo ./install.sh --gpu0-payload /path/gpu0.bin --gpu1-payload /path/gpu1.bin
```

Install for next boot only: `sudo ./install.sh --no-apply`.

## Commands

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
| `status` | Show GPU, vBIOS, payload, power, ECC, service, guard heartbeat |
| `verify` | Compare deterministic TC/FP64/HBM hashes against stock reference |
| `stress` | Hard stress test with ECC/Xid/temp/hash monitoring |
| `apply` | Apply RAM override now |
| `emergency-clear` | Clear guard latch, restore power cap, restart guard |
| `uninstall` | Disable boot services; reboot restores stock |

## Boot guard

`install.sh` enables these permanently:

- `v100-vfe-undervolt.service`: injects payloads before adapters initialize.
- `v100-dual-protection.service`: sets power cap, ECC, persistence, SM clock lock, fan duty.
- `v100-dual-health.service`: monitors ECC, retired pages, Xid, temperature, and power. On a fault it stops GPU work, lowers power cap, turns fans full, writes an emergency log, and stays up.
- `v100-deadman.timer`: restarts/triggers emergency if the guard is active but its heartbeat is stale.

Config: `/etc/v100/undervolt.conf`. Logs: `/var/log/v100-vfe-undervolt.log`, `/var/log/v100-guard.log`, `/var/log/v100-emergency-latest.log`.

## Harder stress test

`bee-undervolt stress --hard` alternates six phases: mixed (Tensor Core + FP32 FFMA + FP64 + ALU + HBM), pure Tensor Core, and pure HBM pattern integrity. It monitors ECC, Xid, temperature, clocks, power, and memory errors, then runs a hash verify. This catches marginal undervolts and unstable HBM.

## Revert

```bash
sudo bee-undervolt uninstall --yes
sudo reboot
```

The physical flash is never modified, so a reboot restores stock firmware.

## Safety

Payloads are tied to exact vBIOS versions. Undervolting can cause silent wrong results. Keep ECC on, keep the power cap, keep the fan/guard services enabled. Test unknown cards from low offsets (+20/+35/+50) upward with `verify` and `stress`.

## For AI agents

See [AGENTS.md](AGENTS.md) for a step-by-step install and validation playbook. Technical details: [docs/TECHNICAL.md](docs/TECHNICAL.md).

## Credits

- [xmm2333/Tesla-v100-vbios-research](https://github.com/xmm2333/Tesla-v100-vbios-research)
- [scvxzf1/v100-vbios-research](https://github.com/scvxzf1/v100-vbios-research)
- [Panchovix/nvidia-vbios-vix-editor](https://github.com/Panchovix/nvidia-vbios-vix-editor)

Not affiliated with NVIDIA. Use at your own risk.

## License

Custom MIT + Anthropic/Claude exclusion license - see [LICENSE](LICENSE). Not legal advice.
