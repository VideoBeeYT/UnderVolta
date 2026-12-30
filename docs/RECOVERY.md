# Recovery: If Something Goes Wrong

**First, stay calm.** UnderVolta never writes or flashes your GPU's physical
SPI flash (vBIOS). It only writes a vBIOS override into the NVIDIA driver's
**RAM registry** (`vbios=`). Unloading the NVIDIA driver or rebooting clears
that RAM override and restores the card's stock vBIOS. Software does not
permanently modify the card's firmware.

- **Try mode (default install):** a plain reboot restores stock; nothing is
  enabled at boot.
- **Persisted mode (`persist`):** the boot service re-applies the payload on
  the next boot. To be certain a reboot returns stock, disable/remove the boot
  services first (commands below) or use GRUB rescue mode.
- **The guard is designed to stop work and stay up:** on a fault it latches
  `/run/v100-guard/emergency.lock`, stops GPU compute, lowers the power cap to
  100 W, **forces chassis fans to full speed (100% = raw PWM 255) regardless of
  `FAN_MODE`**, writes a snapshot, and does **not** power off the machine.
- Physical hardware faults can still exist independently of UnderVolta. This
  guide helps you recover software state and collect evidence; if a real fault
  repeats on stock firmware, contact the card/server vendor.

## Quick recovery by symptom

| Symptom | What it means | Safe recovery |
| --- | --- | --- |
| GPU error / emergency latch; `status` shows `emergency.lock: PRESENT` | Guard detected ECC/Xid/thermal/telemetry fault and halted work | Inspect `/var/log/v100-guard.log`, `/var/log/v100-emergency-latest.log`, `nvidia-smi -q -d ECC,PAGE_RETIREMENT`. Then after understanding the cause: `sudo bee-undervolt emergency-clear` (refreshes baseline via protection reconfigure, restores cap, restarts guard/deadman). If the fault is real and repeats, revert to stock or lower offset |
| `verify` MISMATCH or hash error | Silent wrong result at this offset | Do not persist; back off the offset one step or `sudo bee-undervolt uninstall --yes && sudo reboot` to restore stock |
| `stress` failure (ECC/Xid/temp/memory) | Offset too aggressive or cooling/thermal issue | Stop; do not raise offsets. Inspect `/var/log/bee-undervolt-stress-*.log`, guard log, ECC counters. Back down the failing card or stock; re-soak only after recovery |
| Crash or hang during stress | Card/driver stopped responding or guard halted work | Hard reset / power-button reboot. The RAM override is gone and the card starts stock. If persisted mode hangs again at boot, use GRUB `systemd.unit=rescue.target` and disable the boot services (below) |
| GPU fell off the PCIe bus / Xid 79 / `nvidia-smi` sees no GPU | Driver/GPU communication lost (power, riser, overheating, or hardware) | Shut down, **cold power cycle** (AC off 20-30 s), check PCIe power cables/risers and cooling, boot and run `nvidia-smi`. If it persists on stock, contact vendor |
| Boot problems / NVIDIA driver fails after install | Boot injector or module block interfering (e.g. `nvidia-modeset`/`nvidia-drm` blocked, bad config) | Boot SSH/tty or GRUB `systemd.unit=rescue.target`, disable the four boot services, remove `/etc/modprobe.d/zz-v100-vfe-undervolt.conf`, reboot |
| Want to undo everything / revert to stock | Recovery or end of testing | `sudo bee-undervolt uninstall --yes` then `sudo reboot`. Cold power cycle if GPU still unhealthy |
| Fan control skipped / no controller | V100/V100S cards are passive; cooling is chassis/motherboard fans. Auto-detect only handles Fintek F71889A (`f71882fg`) | Not a fault; normal default is quiet 85% (`FAN_MODE=quiet`), `max` = 100% (raw PWM 255) for hot cards, `custom` = `FAN_PWM` 0-255. On unsupported boards set `FAN_PATH=skip` or manual path/BIOS fan policy and keep chassis airflow. Does not affect stock-vBIOS recovery |
| Overheating after recovery / fans too quiet | Normal mode defaults to quiet 85%; hot cards or poor airflow need more | Verify `nvidia-smi` temps/logs; set `sudo bee-undervolt fan max` (100%) or safe custom PWM; emergency/critical guard paths always force 100% regardless of mode. Never lower fans while hot |

## Step-by-step recovery

### 1. Stop GPU work and inspect (if the system is up)

```bash
# See what happened (save these outputs if asking for help)
sudo tail -n 120 /var/log/v100-guard.log
sudo cat /var/log/v100-emergency-latest.log
nvidia-smi -q -d ECC,PAGE_RETIREMENT
nvidia-smi --query-gpu=index,name,pci.bus_id,vbios_version,power.limit,power.draw,temperature.gpu,ecc.mode.current --format=csv
journalctl -k -b --no-pager | grep -iE 'NVRM|Xid' | tail -n 40
sudo bee-undervolt status
```

Expected healthy state: `nvidia-smi` lists all GPUs; `ECC` is `Enabled`; corrected/
uncorrected ECC errors and retired pages are unchanged/zero; `emergency.lock:
clear`; services `active` as expected; guard log shows no new `EMERGENCY` lines.

Note: aggregate double-bit ECC counters can persist until the NVIDIA driver is
reloaded; a reboot or module reload resets that view. After our GPU1 +300
failure, GPU1 was moved off +300 while GPU0 stayed at +200; GPU1 was later
tested at +200 and the fresh 300 s soak at GPU0 +200 / GPU1 +200 gave STRESS
OK, 0 ECC/Xid/memory errors, hashes identical, max_temp 65.0 C, max_power
191.9 W (65 C warm-tier cap temporarily 130 W, restored 200 W after ~120 s;
min SM 645 MHz transient under that cap).

### 2. Clear an emergency latch safely

If the snapshot confirms a transient/offset-related fault and you understand
the cause:

```bash
sudo bee-undervolt emergency-clear
```

What it does: stops deadman/health, removes `/run/v100-guard/emergency.lock`,
restores `POWER_CAP_W` on every GPU, restarts `v100-dual-protection.service` so
`guard --configure` records a **fresh ECC/Xid baseline** (so persistent
aggregate counters do not immediately re-latch), then restarts health and
deadman timer. Expected output ends with
`emergency lock cleared, power cap restored to 200 W, guard restarted` (or
your configured cap).

If a real hardware-like fault (Xid 172/48/13, uncorrectable ECC, new retired
pages) repeats after backoff or on stock settings, do **not** keep clearing the
latch: revert to stock and investigate hardware/cooling/power.

### 3. Back off an offset or revert to stock

- **Back off (recommended for a failing card):** use a lower offset or stock
  for that card; e.g. try mode at uniform `+100` with its own dump:
  `sudo ./install.sh --gpuN-dump /etc/v100/gpuN_vbios_backup.rom` (or
  `sudo bee-undervolt calibrate`), then `verify` and `stress --hard --seconds 600`.
  Offsets are per card; do not copy one card's offset to another.
- **Full uninstall/revert to stock:**

```bash
sudo bee-undervolt uninstall --yes
sudo reboot
```

`uninstall --yes` disables/stops `v100-vfe-undervolt.service`,
`v100-dual-protection.service`, `v100-dual-health.service`,
`v100-deadman.timer`/`v100-deadman.service`, and removes
`/etc/modprobe.d/zz-v100-vfe-undervolt.conf`. It leaves `/etc/v100` config and
your dump/payload files in place for later; the physical SPI flash was never
touched.

### 4. Boot problems: SSH/tty or GRUB rescue, then disable services

If normal boot has no NVIDIA driver, hangs, or you cannot log in:

**Option A - SSH or local tty/root shell:**

```bash
sudo systemctl disable --now \
  v100-vfe-undervolt.service \
  v100-dual-protection.service \
  v100-dual-health.service \
  v100-deadman.timer \
  v100-deadman.service
sudo rm -f /etc/modprobe.d/zz-v100-vfe-undervolt.conf
sudo reboot
```

**Option B - GRUB rescue mode:** at the GRUB menu press `e`, append
`systemd.unit=rescue.target` to the line starting with `linux`, then press
`Ctrl+X` or `F10` to boot. At the root shell run the same commands above (omit
`sudo` if already root), then `reboot`.

Removing the modprobe block + disabling `v100-vfe-undervolt.service` stops the
RAM override from being injected on boot; the next boot loads the stock vBIOS
and normal NVIDIA driver. `sudo ./install.sh --uninstall` from the repo also
disables all UnderVolta services and removes the modprobe block if the CLI is
unavailable.

### 5. Cold power cycle for GPU-off-bus / Xid 79 / no GPU visible

A warm reboot may not reset a GPU that fell off the PCIe bus:

1. Shut down the machine (`sudo poweroff`; hold the power button if needed).
2. Switch off the PSU or unplug AC power; wait 20-30 seconds.
3. Check PCIe power cables and riser seating (with power off), and check
   fans/heatsinks/airflow. V100/V100S cards are passive - chassis fans must
   move air across them.
4. Power on, enter BIOS/UEFI if needed, confirm the GPU is present, boot Linux,
   and check `nvidia-smi` and `nvidia-smi -q -d ECC,PAGE_RETIREMENT`.
5. If the GPU is still missing after cold boot and reseating, try it in another
   slot/host; if it still fails on stock, treat it as a hardware fault and
   contact the vendor.

### 6. Verify that recovery succeeded

```bash
nvidia-smi
nvidia-smi -q -d ECC,PAGE_RETIREMENT
sudo bee-undervolt status
sudo bee-undervolt verify
sudo bee-undervolt stress --hard --seconds 60
```

Expected:
- `nvidia-smi` shows all cards with driver version and no errors; GPU names
  V100/V100S, vBIOS version visible; ECC `Enabled`; retired/pending `0/No`.
- `status`: `emergency.lock: clear`; services show expected active/inactive
  state (after full uninstall they should be inactive/disabled); config and
  reference-hash info shown.
- `verify`: no `MISMATCH`; hashes compare to stock reference (if stock hashes
  were saved). If no reference exists it warns - not a pass.
- `stress --hard --seconds 60`: `STRESS OK (no ECC/Xid/temp/memory errors)` and
  post-stress verify passes. Run a longer soak (`--seconds 600`) before
  persisting any offset. Do not stress a known-failing offset.
- After any GPU was missing/faulted, re-check `dmesg`/`journalctl -k -b` for
  new `NVRM: Xid` lines.

## What NOT to do

- **Do NOT run `nvflash` write/flash commands or touch the SPI flash.** The
  override lives only in driver RAM; no firmware write is needed or wanted.
- **Do NOT disable ECC** (`nvidia-smi -e 0`) to hide errors or "make it pass".
  ECC is a safety net; disabling it can turn correctable faults into silent
  corruption or crashes.
- **Do NOT ignore or force past** Xid, ECC, retired-page, temperature, or hash
  mismatches. Do not clear `emergency.lock` blindly without reading the
  snapshot and lowering/reverting offsets if needed.
- **Do NOT overclock HBM** or change memory clocks (V100 877 MHz, V100S ~1107
  MHz stay stock), and do not lock V100S to 1380 MHz.
- **Do NOT repeatedly stress a failing offset** hoping it settles; back off or
  revert to stock first.
- **Do NOT delete logs/snapshots** before capturing them for diagnosis.
- **Do NOT panic:** a card running a RAM override is not permanently changed.
  Unload the driver or reboot (with boot services disabled if persisted) and
  it returns to stock firmware. The guard intentionally halts work instead of
  powering off the machine so you can inspect it.

## Safety notes (V100 / V100S and fans)

- V100 behavior: 200 W cap, SM 1380 MHz lock, HBM 877 MHz stock. V100S is
  supported structurally (`sm_70`) but **untested**; it uses 250 W stock cap,
  no SM 1380 lock, HBM2e ~1107 MHz stock - never apply V100-only clock/HBM
  assumptions to V100S.
- Fan auto-detect only supports the Fintek F71889A (`f71882fg`) motherboard
  controller on our test rig; V100/V100S cards have no onboard fans and are
  cooled by chassis/motherboard fans. Normal fan speed is `FAN_MODE=quiet`
  (85% = raw PWM 217, default), `max` (100% = raw PWM 255, for cards that
  overheat), or `custom` (`FAN_PWM` 0-255). The guard's emergency and critical
  thermal paths always force 100% (255) regardless of mode; never lower fans
  while GPUs are hot. Boards without a supported controller skip fan control
  cleanly (`FAN_PATH=skip` or manual path); keep chassis cooling working.
- UnderVolta undervolting is optional and card-specific. New/unknown cards
  start at the uniform +100 floor; verify, run a 600 s hard soak/calibration,
  and back off on any anomaly. Our rig offsets (GPU0 +200 / GPU1 +200) are for
  our two cards only.

## Information to collect if you need help

Provide these (redact anything sensitive) when asking for support:

- `/var/log/v100-guard.log`, `/var/log/v100-emergency-latest.log` and newest
  `/var/log/v100-emergency-*.log`, `/var/log/bee-undervolt-stress-*.log`,
  `/var/log/bee-undervolt-calibrate-*.log`.
- `nvidia-smi -q`, `nvidia-smi -q -d ECC,PAGE_RETIREMENT`,
  `journalctl -k -b --no-pager | grep -iE 'NVRM|Xid'`.
- `cat /etc/v100/undervolt.conf` (remove any secrets), GPU models/vBIOS,
  driver/CUDA versions, and what you were running.

See also [TROUBLESHOOTING.md](TROUBLESHOOTING.md), [TECHNICAL.md](TECHNICAL.md),
and [UnderVolta README](../README.md).
