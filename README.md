# UnderVolta

**One-command, RAM-only VFE undervolt + Linux boot guard + hard stress/verify for NVIDIA Tesla V100 (sm_70).**

Lower power/heat at stock 1380 MHz clock, with **no physical vBIOS flash writes**. Measured on two Tesla V100-PCIE-16GB cards at stock SM 1380 MHz / HBM 877 MHz under tensor-core + FFMA stress:

| GPU | Stock power | Undervolted power | Saving |
| --- | ---: | ---: | ---: |
| GPU0 (`88.00.8D.00.08`) | 113 W | **88 W** (+300 VFE) | **âˆ’22.1 %** |
| GPU1 (`88.00.4F.00.04`) | 114 W | **91â€“92 W** (+300 VFE) | **âˆ’20.2 %** |

FFMA/MMA result hashes are identical to stock; ECC corrected/uncorrected and retired pages stayed 0/0. The reference boot default is **GPU0 +200 / GPU1 +300** for margin (both +300 also passed).

![UnderVolta](assets/beeundervolt-v100.png)

> **Safety:** undervolting can cause silent wrong results, not just crashes. Payloads are firmware-specific; always let the installer verify deterministic hashes and run the hard stress test. Never flash the payload to SPI, never change HBM clocks, keep ECC + power cap + fans + guard enabled. Not affiliated with NVIDIA. Use at your own risk.

## Install â€” one command

On the Linux server with V100s (root, `nvidia-smi` working, `nvcc` available for stress tools; no GPU compute jobs running):

```bash
git clone https://github.com/VideoBeeYT/UnderVolta.git
cd UnderVolta
chmod +x install.sh scripts/bee-undervolt scripts/v100-*.sh scripts/v100-*.py
sudo ./install.sh
```

That is it. `install.sh` automatically:

1. detects every V100, its PCI BDF and **vBIOS version**;
2. matches the right payload + requested VFE offset from `payloads/manifest.tsv` and copies it to `/etc/v100/`;
3. installs the RAM vBIOS injector, guard, deadman, fan control, `bee-undervolt` CLI, and systemd units;
4. builds the hard stress/verify binary (`bee_gpu_stress`);
5. enables the **permanent boot services**: `v100-vfe-undervolt.service`, `v100-dual-protection.service`, `v100-dual-health.service`, `v100-deadman.timer`;
6. records **stock deterministic hashes** (TC + FP64 + HBM integrity);
7. stops guard/deadman in the safe order, injects the RAM VBIOS override now, and restarts guard/deadman;
8. re-runs deterministic hashes (**stock vs undervolt equality**) and runs a **hard stress test** (`--hard`, alternating mixed / Tensor Core / HBM phases);
9. if hash or stress fails, automatically disables the boot undervolt and tells you to reboot.

Want to install only for next boot? `sudo ./install.sh --no-apply`. Long soak after install? `sudo bee-undervolt stress --hard --seconds 300`.

> **No matching vBIOS in manifest?** The installer stops and lists what is available. Supply your own payloads generated from your card's vBIOS backup: `sudo ./install.sh --gpu0-payload /path/gpu0.bin --gpu1-payload /path/gpu1.bin --gpu0-offset 200 --gpu1-offset 300`. See [docs/TECHNICAL.md](docs/TECHNICAL.md).

## Easy day-to-day commands

```bash
sudo bee-undervolt status            # GPUs, vBIOS, payload, power, ECC, services, guard heartbeat
sudo bee-undervolt verify            # deterministic TC/FP64/HBM hash check vs stock reference
sudo bee-undervolt stress            # 60 s mixed TC+FFMA+FP64+ALU+HBM stress
sudo bee-undervolt stress --hard --seconds 300   # 6 alternating mix/TC/HBM phases + 2 GiB HBM check
sudo bee-undervolt stress --seconds 120 --mem-mb 4096
sudo bee-undervolt apply             # re-apply RAM override now (safe service ordering)
sudo bee-undervolt autoconfig --gpu0-offset 200 --gpu1-offset 300   # re-detect/regenerate config
sudo bee-undervolt emergency-clear   # clear guard latch, restore power cap, restart guard
sudo bee-undervolt uninstall --yes   # disable boot services; reboot restores stock
```

`status` also shows whether `/run/v100-guard/emergency.lock` is present.

## Boot guard (starts with Linux)

The guard is a full systemd service stack installed and enabled by `install.sh`:

- `v100-vfe-undervolt.service` â€” earliest boot unit; loads `nvidia` with modeset/drm blocked, writes per-GPU `vbios=` registry payloads **before** adapters open, forces init, logs to `/var/log/v100-vfe-undervolt.log`.
- `v100-dual-protection.service` â€” configures each detected V100: 200 W cap, ECC enabled, persistence, SM clock lock (default `1380,1380`), Fintek fan duty 85% (auto-detected; safe no-op if no Fintek controller). Generates the guard baseline (`/run/v100-guard/baseline.json`).
- `v100-dual-health.service` â€” always-on guard with **100 ms fast ECC/retired-page watcher** + 2 s temperature/power/Xid telemetry. On first new ECC (corrected or uncorrected), retired page, ECC-mode fault, NVRM Xid, thermal limit, or telemetry failure it latches `/run/v100-guard/emergency.lock`, kills GPU compute/known inference units, drops power cap to 100 W, sets full fans, snapshots `/var/log/v100-emergency-*.log`, and leaves the host up (alert-only, no auto poweroff). It also adapts power cap by temperature tiers (65/70/75 C).
- `v100-deadman.timer` / `v100-deadman.service` â€” checks the guard heartbeat every 5 s. If the guard is **active** and its armed heartbeat is stale >60 s, it calls the guard's emergency path. If you intentionally stop the guard (e.g. benchmarks), the deadman checks `systemctl is-active v100-dual-health.service` and will **not** trip; still stop both `v100-deadman.timer` and `v100-dual-health.service` together when doing maintenance.

Auto-config lives in `/etc/v100/undervolt.conf`: it supports any number of matching V100s (`GPU0_BDF`, `GPU0_PAYLOAD`, `GPU1_BDF`, `GPU1_PAYLOAD`, â€¦ up to 4), configurable power cap, fan PWM, temperature thresholds, GPU name match, and units to stop during emergency. The guard auto-detects GPU UUIDs/BDFs and the fan controller â€” no hardcoded UUIDs.

Emergency log inspection:

```bash
cat /var/log/v100-guard.log
cat /var/log/v100-emergency-latest.log
sudo bee-undervolt emergency-clear
```

## Harder stress + verification (`bee_gpu_stress`)

Built from `scripts/stress/bee_gpu_stress.cu` (no torch needed):

- **TC + FP32 FFMA + FP64 + integer ALU** stress kernel with deterministic per-thread output hashes.
- **HBM pattern fill + verify** kernel over a large buffer (512 MB default, 2 GB in `--hard`, up to 50% free VRAM) with full-buffer read-back integrity checks.
- `--mode verify`: fixed workload; prints deterministic `tc_hash`, `fp64_hash`, `mem_hash` JSON; `bee-undervolt verify` compares against `/etc/v100/bee-undervolt/stock_hashes.json` saved before applying the undervolt.
- `bee-undervolt stress --hard`: alternates **mixed** (all kernels concurrent on separate streams), **pure Tensor Core** (max power/voltage-droop), and **pure HBM integrity** phases, repeating twice over the duration; monitors ECC counters, retired pages, Xid, temperature, clocks, power and every phase's JSON report; then runs a post-stress deterministic verify. This is designed to expose marginal undervolts and unstable/recovered HBM pages that a short burn-in hides.
- Stress fails (nonzero) on any new corrected/uncorrected ECC, retired page, Xid, temperature threshold, memory mismatch, process error, or post-stress hash mismatch.

## Why it is safe / how to revert

- **RAM only:** the driver reads `vbios=<payload>` from `/proc/driver/nvidia/gpus/<BDF>/registry`; the physical flash is never written. Reboot or `rmmod nvidia` restores stock.
- **Revert:** `sudo bee-undervolt uninstall --yes` then `sudo reboot` (or `sudo ./install.sh --uninstall`). The physical SPI flash is untouched.
- **Manual test without persistent boot install:** use `install.sh --no-apply`, then `sudo bee-undervolt apply`; reboot reverts.
- Match payload to exact vBIOS version; start unknown cards at low offsets (`+20/+35/+50`) and step up with `verify` + `stress` after each step; back off one step on any anomaly.
- Never change memory clock (HBM must stay stock 877 MHz, especially with recovered HBM pages).

## Repository layout

```
install.sh                  one-command installer/autoconfig/apply/verify/stress
AGENTS.md                   step-by-step playbook for AI/automation agents installing this repo
assets/                     UnderVolta infographic
docs/TECHNICAL.md           VFE mechanism, exact offsets, results, guard/stress/validation details
payloads/                   manifest.tsv + RAM payloads (exact vBIOS versions + SHA256)
scripts/bee-undervolt       installed CLI (/usr/local/sbin/bee-undervolt)
scripts/v100-vfe-undervolt.sh   per-GPU RAM vBIOS injector
scripts/v100-guard.py       Linux boot guard (auto-detect GPU/fan, ECC/Xid/thermal, 100 ms watcher)
scripts/v100-deadman.py     heartbeat deadman (safe when guard intentionally stopped)
scripts/v100-fan-max.sh     auto-detected Fintek fan duty re-assert
scripts/undervolt.conf.example  /etc/v100/undervolt.conf template
scripts/systemd/            v100-dual-protection / health / deadman units
scripts/stress/bee_gpu_stress.cu  deterministic verify + harder concurrent stress
scripts/stress/             older stress_clock.py, hard_stress.cu, verify kernels, ecc helpers
scripts/make_beeundervolt_png.py  infographic generator
scripts/inject_*.sh         low-level manual injection helpers (reference)
results/                    raw stress_clock.py ladder logs
```

## Measured power ladder (reference boards)

`stress_clock.py` (tensor-core + FFMA, locked 1380 MHz, 8 s/sample):

| VFE offset | GPU0 power | GPU1 power |
| ---: | ---: | ---: |
| stock | 113 W | 114 W |
| +50 | â€” | 109 W |
| +75 | â€” | 107 W |
| +100 | â€” | 105 W |
| +125 | â€” | 103 W |
| +150 | â€” | 102 W |
| +175 | â€” | 98 W |
| +200 | 94 W | 97 W |
| +250 | â€” | 92 W |
| +300 | **88 W** | **91â€“92 W** |
| +400 | 87 W | ~92 W |
| +500 | 87 W | ~92 W |

Curve flattens at the voltage floor; we backed off from +400/+500. Board-to-board variation is real â€” validate your own cards.

## For AI agents & automation

See **[AGENTS.md](AGENTS.md)** for a complete playbook for Claude / DeepSeek / Codex / other agents: pre-flight checks, one-command install, post-install hash/stress verification, service/deadman handling, failure recovery, and hard safety rules.

## Credits

Research/tooling inspiration and thanks:

- [xmm2333/Tesla-v100-vbios-research](https://github.com/xmm2333/Tesla-v100-vbios-research) â€” VFE/Image3 tooling and GPC offset method
- [scvxzf1/v100-vbios-research](https://github.com/scvxzf1/v100-vbios-research) â€” Linux RAM registry injection/table derivation
- [Panchovix/nvidia-vbios-vix-editor](https://github.com/Panchovix/nvidia-vbios-vix-editor) â€” VFE encoder utilities

Payloads here built/validated independently on two Tesla V100-PCIE-16GB cards.

## License

Custom **MIT + Anthropic/Claude Exclusion** license â€” see [LICENSE](LICENSE). In short: permissive for everyone except Anthropic PBC and its affiliates/Claude-branded use; individual end users may run it with the tools of their choice. This is not legal advice.
