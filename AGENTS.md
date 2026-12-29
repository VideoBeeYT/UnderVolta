# AGENTS.md - UnderVolta agent installation playbook

This file is for an AI coding agent helping a user try, validate and (only
after clean tests) persist UnderVolta on a Linux server with NVIDIA Tesla V100
GPUs. Work carefully and do not skip the safety gates.

- Repo: https://github.com/VideoBeeYT/UnderVolta
- CLI command: `bee-undervolt` (historical name; the project is UnderVolta)
- Supports V100 only (`sm_70`), Linux with systemd, 1-4 contiguous V100 GPUs.
- **No modified NVIDIA firmware is shipped in this repo.** Payloads are built
  locally from the user's own vBIOS dump.

## What this repo does

- Builds a per-GPU **RAM-only** VBIOS payload from the card's own vBIOS dump
  (using `tools/build_vfe_payload.py` or upstream tools) and writes it to the
  NVIDIA driver's per-GPU registry (`vbios=`) before adapters initialize. The
  VFE voltage/frequency curve shifts up for lower voltage at the stock 1380 MHz
  clock.
- Never writes physical flash. `rmmod nvidia` or a reboot restores stock.
- **Try before boot:** the default install applies the RAM override for the
  current boot only, verifies and hard-stresses, and does NOT enable persistent
  boot units. Persistence is explicit (`bee-undervolt persist` or
  `install.sh --persist`).
- Never changes HBM memory clock (keep 877 MHz stock).
- Installs an opt-in boot guard and deadman (`v100-dual-health.service` +
  `v100-deadman.timer`) that enforces power cap/ECC/fans, watches ECC/retired
  pages/Xid/temperature, and latches an emergency stop without powering off.
- Installs the `bee-undervolt` CLI for autoconfig, apply, persist, hash
  verification, and a harder TC+FFMA+FP64+ALU+HBM stress test.
- Fan control targets the motherboard Fintek F71889A (`f71882fg`) as on our
  test box. V100 cards are passive with no onboard fans.

## How vBIOS versions and payloads are handled (read first)

- **No `.bin` payloads are shipped.** `payloads/` contains documentation and
  `manifest.tsv` metadata/hashes for our two test boards only. You cannot
  install from a manifest row without the user's own payload or vBIOS dump.
- The installer/CLI auto-detects every card's PCI BDF and vBIOS version, then
  prepares **each card's payload independently** from:
  1. an explicit payload built from that card's own vBIOS dump
     (`--gpu0-payload FILE` / `--gpu1-payload FILE`; GPU0/GPU1 flags), or
  2. a dump passed with `--gpu0-dump FILE` / `--gpu1-dump FILE` (the installer
     calls `tools/build_vfe_payload.py` for the exact detected vBIOS + offset),
     or
  3. an auto-detected full vBIOS backup at
     `/etc/v100/gpu0_vbios_backup.rom` / `/etc/v100/gpu1_vbios_backup.rom`
     (when no explicit payload/dump is given for that GPU).
- Generator contract:
  `python3 tools/build_vfe_payload.py --dump <full_rom.rom> --vbios <detected_version> --offset <positive_int> --output <out.bin>`
  It exits nonzero unless the dump's own vBIOS matches `--vbios`, and outputs
  the RAM payload (`rom[0xA00:]`) with the VFE offset applied and checksums
  fixed. It does not obtain firmware from anywhere; it only edits the user's
  own dump. If the generated payload's vBIOS+offset matches a manifest metadata
  row, the installer also checks its size/SHA-256 against that reference and
  refuses on mismatch.
- **Mixed/different vBIOS versions across cards are supported** when every
  card is covered by its own dump/payload. Never reuse one card's payload on a
  card with a different vBIOS.
- **Unknown vBIOS, mismatched dump vBIOS, or a missing payload/dump is refused
  safely (fail closed)** before anything is installed or changed. No offset is
  guessed and no other firmware's payload is reused.
- UnderVolta does **not** obtain or download firmware and does not invent VFE
  layouts for arbitrary unknown vBIOS versions. For a board with no known VFE
  layout, the user must derive it from their own vBIOS dump with the upstream
  tools (`xmm2333/Tesla-v100-vbios-research`,
  `Panchovix/nvidia-vbios-vix-editor`; see `payloads/README.md` and
  `docs/TECHNICAL.md`).

## Conservative defaults and silicon variation

- Recommended starting offsets are **+20 for GPU0 and +35 for GPU1+** (the
  installer/autoconfig defaults).
- A matching vBIOS version does **not** imply an offset is safe. Cards vary in
  silicon quality and voltage/frequency behavior.
- Our tested **+200 / +300** offsets were validated only on our two reference
  cards. Pass them explicitly (`--gpu0-offset 200 --gpu1-offset 300`) only
  after understanding the risk and only after soak-testing lower steps.
- Always soak-test (`verify` + `stress --hard --seconds 60` or `300`, plus a
  reboot test in try mode) before raising offsets or persisting. Back off one
  step on any anomaly; undervolt failures can be silent wrong results.

## Hard safety rules

1. **Never** `nvflash`/flash/write the physical SPI flash. Only the RAM registry
   override (`vbios=` in `/proc/driver/nvidia/gpus/<BDF>/registry`). vBIOS dumps
   must be read-only backups.
2. **Never** change memory clocks (HBM stays stock 877 MHz). Do not touch
   memory OC settings.
3. Keep ECC enabled, persistence on, power limit at the configured cap
   (default 200 W), and cooling working. Do not disable the guard or deadman
   permanently.
4. Payloads must come from **that card's own vBIOS dump** and match its exact
   vBIOS version. If the dump/tool cannot produce a payload for the exact
   vBIOS, stop and report it; never reuse another firmware's payload or guess.
5. Stop GPU compute/inference first and ask the user before applying. Do not
   use `--force` to bypass busy or nvcc gates unless the user explicitly agrees.
6. Do not claim success until `verify` (with stock reference hashes recorded)
   and `stress --hard` both pass. If `nvcc` is missing the installer does not
   apply the undervolt and exits 1; install the CUDA toolkit first.
7. Try first; persist only after clean soak tests and (ideally) a reboot test.
8. If verification or stress fails, do not persist; revert to stock or lower
   the offset.

## Step 1 - Clone and pre-flight checks

Run on the target Linux server:

```bash
git clone https://github.com/VideoBeeYT/UnderVolta.git
cd UnderVolta
id -u                                   # root or sudo available?
nvidia-smi --query-gpu=index,name,uuid,pci.bus_id,vbios_version,power.limit,power.draw,ecc.mode.current,clocks.current.memory --format=csv
nvidia-smi --query-compute-apps=pid,process_name,memory.used --format=csv
command -v nvcc || ls /usr/local/cuda/bin/nvcc
python3 --version; test -x /usr/bin/python3 && echo /usr/bin/python3 OK
systemctl --version | head -1
nvidia-smi -q -d ECC,PAGE_RETIREMENT
journalctl -k -b --no-pager | grep -iE 'NVRM|Xid' || true
```

- All visible GPUs must be Tesla V100, 1-4 GPUs with contiguous indices from 0.
- Stop inference/serving processes; confirm no compute apps are listed.
- Note any pre-existing Xid/ECC/retired-page counts (the guard baselines
  existing counters and acts on new faults, but report hardware problems).
- `nvcc` is required for `verify` and `stress`.
- Ask the user for a full read-only vBIOS dump of each card (save as
  `/etc/v100/gpu0_vbios_backup.rom` and `gpu1_vbios_backup.rom`, or note the
  paths for `--gpu0-dump` / `--gpu1-dump`). Verify each dump has the vBIOS
  version reported by `nvidia-smi`.

## Step 2 - Fan discovery and linking (AI agent must do this)

V100 cards are passive with **no onboard fans**; cooling comes from chassis /
radiator fans driven by the motherboard. Before persisting, discover and map
the fans that actually cool the GPUs:

UnderVolta provides the discovery tool `/usr/local/libexec/v100-fan-max.sh`
(repo copy: `scripts/v100-fan-max.sh`). Run it as root after install:

```bash
sudo /usr/local/libexec/v100-fan-max.sh --discover            # probe, correlate, persist mapping
sudo /usr/local/libexec/v100-fan-max.sh --discover --dry-run  # report only, no writes
sudo /usr/local/libexec/v100-fan-max.sh --discover --no-thermal  # skip GPU warmup correlation
```

What `--discover` does: scans hwmon/platform PWM channels and fan RPM sensors
(`/sys/class/hwmon/hwmon*/name`, `pwm*`, `pwm*_enable`, `fan*_input`, Fintek
`/sys/devices/platform/f71882fg.*`), safely pulses each PWM channel one at a
time (bounded duty, original state restored), maps PWM -> RPM sensor (including
Fintek channel-index offsets), optionally runs a short bounded GPU warmup with
`bee_gpu_stress` to correlate GPU temperature response, then persists
`FAN_PATH` and `FAN_PWM_CHANNELS` in `/etc/v100/undervolt.conf` and verifies
duty readback. It refuses if an emergency lock is present or GPUs are too hot.
It prefers GPU-thermal-linked channels, then RPM-responsive channels, then a
controllable-PWM fallback (which warns that response was unconfirmed). Boards
with no controllable PWM fans cleanly persist `FAN_PATH=skip`.

1. **Discover controllers / channels.**
   - Run `--discover --dry-run` first to inspect the PWM/RPM map and selected
     channels without changing anything, then run `--discover` (sudo).
   - Manually verify if needed: `pwm*`/`pwm*_enable`/`fan*_input` under each
     hwmon; Fintek F71889A appears as `f71882fg`.
   - Auto-detect in UnderVolta only supports Fintek F71889A (`f71882fg`).
2. **Identify which fans actually cool the GPUs.**
   - V100 cards are passive with no onboard fans. Use the discovery probe's
     RPM response and GPU thermal correlation (or run `bee-undervolt stress`
     and watch which RPM sensors change/temperatures respond) to select only
     channels whose airflow cools the V100s/heatsinks. Do not blindly assume
     every chassis fan is a GPU fan; if a channel controls only non-GPU fans,
     exclude it from `FAN_PWM_CHANNELS`.
3. **Link/configure those channels** in `/etc/v100/undervolt.conf`:
   - `FAN_PATH=auto` only when the auto-detected Fintek F71889A is the right
     controller; otherwise the explicit `FAN_PATH=/sys/devices/platform/<controller>`
     (or hwmon path) persisted by discovery, or `FAN_PATH=skip`
     (`none`/`off` also disable).
   - Discovery persists the selected `FAN_PATH` and `FAN_PWM_CHANNELS` (e.g.
     `1,3`); `FAN_PWM` default 217 = 85%. If channels are not mapped, set
     `FAN_CHANNELS` (1..FAN_CHANNELS fallback). Keep `SM_CLOCK_LOCK`,
     `POWER_CAP_W`, `ECC_ENFORCE` at safe values.
4. **Test that RPM rises with duty.** Change duty or `FAN_PWM`, confirm the
   mapped `fan*_input` RPM rises and that PWM readback equals the configured
   duty; check GPU temperatures under `stress --hard`. Restore desired duty.
5. **Persist only after tests.** Apply config (`sudo bee-undervolt apply` or
   rerun the try install), soak-test, then `sudo bee-undervolt persist` (or
   `install.sh --persist`). Reboot and confirm fan duty/RPM and guard state.
6. **No controllable fans:** `--discover` persists `FAN_PATH=skip` cleanly;
   also set `FAN_PATH=skip` manually if discovery cannot run. Explicitly warn
   the user that UnderVolta cannot control cooling on this board and that
   server/chassis fan policy and airflow must be handled manually. Do not fail
   the install because fan control is unsupported or no controller exists.

## Step 3 - Try install (current boot only, default)

```bash
sudo ./install.sh --gpu0-dump /path/gpu0_vbios_backup.rom --gpu1-dump /path/gpu1_vbios_backup.rom
```

If backups are at `/etc/v100/gpu0_vbios_backup.rom` and
`/etc/v100/gpu1_vbios_backup.rom`, plain `sudo ./install.sh` auto-detects them.
The default is try-only (no persistent boot units). Recommended longer stress:
add `--stress-seconds 60`; add `--fan-discover` to run fan discovery and
persist the detected fan mapping.

Options:

| Option | Meaning |
| --- | --- |
| `--gpu0-offset N`, `--gpu1-offset N` | Positive VFE offset; defaults **20** (GPU0), **35** (GPU1+) |
| `--gpu0-dump FILE`, `--gpu1-dump FILE` | Full vBIOS dump for that GPU; installer builds a payload locally for the exact detected vBIOS + offset |
| `--gpu0-payload FILE`, `--gpu1-payload FILE` | Explicit prebuilt payload from that card's own dump (GPU0/GPU1 only; copied as-is; cannot combine with the matching dump flag) |
| `--stress-seconds S` | Non-negative hard stress time (default 30; `0` skips stress, verify still runs) |
| `--persist` | After successful validation, enable the four persistent boot units (rejected with `--no-apply`) |
| `--fan-discover` | Run `v100-fan-max.sh --discover` after autoconfig and persist the detected fan mapping |
| `--no-apply` | Install files/config and start guard transiently without applying; exits 0; cannot be combined with `--persist` |
| `--reset-stock-hashes` | Overwrite existing stock reference hashes before apply |
| `--force` | Allow busy GPUs and allow apply without nvcc verification (risky; skips stock hashes/verify/stress) |
| `-y`, `--yes` | Accepted; non-interactive is already the default |
| `--uninstall` | Disable all UnderVolta services and remove the modprobe block; reboot restores stock |
| `-h`, `--help` | Show usage (authoritative for this version) |

What the default (try-only) installer does:

1. Checks repo files, root, `systemctl`, `python3` (and `/usr/bin/python3`),
   `nvidia-smi`/GPU visibility, and (unless `--no-apply`/`--force`) busy GPUs.
2. Runs a read-only preflight: every GPU must have an explicit payload, a dump
   (`--gpuN-dump` or auto-detected `/etc/v100/gpuN_vbios_backup.rom`), and the
   dump's vBIOS must match the detected card. Unknown/mismatched vBIOS, missing
   dump/payload, non-V100 GPUs, more than 4 GPUs, non-contiguous indices, or
   non-positive offsets abort **before anything is installed or changed**.
3. Installs payloads/scripts/units/CLI; copies the repo `payloads/` metadata
   (no binary firmware).
4. Builds `/usr/local/libexec/bee-undervolt/bee_gpu_stress` with `nvcc` if
   available; if missing or build fails it warns (`STRESS_OK=0`).
5. Builds payloads from the user's own dumps via
   `tools/build_vfe_payload.py` and runs `bee-undervolt autoconfig` to write
   `/etc/v100/undervolt.conf`. Explicit payloads are copied as-is. Failure
   aborts without applying.
6. **Does NOT enable persistent boot units.** It disables any previously
   enabled boot units for the next boot and starts protection/health/deadman
   transiently for this boot only. If `nvcc` is unavailable (and no `--force`),
   it warns, starts guard transiently on stock, does not apply the undervolt,
   and exits 1. With `--fan-discover`, runs fan discovery after autoconfig
   (warns and continues with FAN_PATH=auto if discovery fails).
7. With `--no-apply`: installs files/config, starts the guard transiently on
   stock, prints next steps, and exits 0 without applying or persisting
   (`--no-apply --persist` is invalid). If nvcc is missing it only warns.
8. Records stock hashes to `/etc/v100/bee-undervolt/stock_hashes.json` (kept if
   present unless `--reset-stock-hashes`) when the stress binary exists, then
   applies the RAM override for the current boot via `bee-undervolt apply`.
   `apply` pre-checks payload/BDF/GPU/busy state, stops guard units, runs the
   injector, and restarts guard units transiently (it never enables them).
9. Runs `verify` and (unless `--stress-seconds 0`) `stress --hard --seconds S`.
   Any failure rolls back: stops/disables boot services and exits 2.
10. With `--persist` and success only, enables the four boot units
    (`v100-vfe-undervolt.service`, `v100-dual-protection.service`,
    `v100-dual-health.service`, `v100-deadman.timer`). Without `--persist`,
    reboot restores stock.

Notes:
- The injector reads GPU slots `GPU0`..`GPU3` from `/etc/v100/undervolt.conf`.
- Without `nvcc`, install CUDA toolkit and re-run `sudo ./install.sh` (try) or
  `sudo ./install.sh --persist` (persist after success).
- `--no-apply` does not verify anything; to record stock hashes while stock,
  run `sudo bee-undervolt verify --save-stock`, then `apply` + verify + stress.

## Step 4 - Verify and soak-test the try session

```bash
sudo bee-undervolt status
sudo bee-undervolt verify
sudo bee-undervolt stress --hard --seconds 300
systemctl is-active v100-dual-protection v100-dual-health v100-deadman.timer
systemctl is-enabled v100-vfe-undervolt v100-dual-protection v100-dual-health v100-deadman.timer
cat /var/log/v100-vfe-undervolt.log
cat /var/log/v100-guard.log
journalctl -k -b --no-pager | grep -iE 'NVRM|Xid' || true
```

Expected in try mode:
- `status`: emergency lock clear, guard heartbeat `armed=True` with small age,
  GPUs show `ecc=Enabled`, power cap 200 W; config shows the generated payload
  path and offsets (default +20/+35).
- `verify`: `GPU<n> ... tc=... fp64=... mem=... mem_errs=0 [compare]` and no
  `MISMATCH`; exit 0. A missing reference warning / `[no-reference]` is not a
  pass. Unreadable reference or missing per-GPU reference exits nonzero.
- `stress --hard`: exit 0, `STRESS OK (no ECC/Xid/temp/memory errors)`, logs
  max temp/power/min SM clock, writes `/var/log/bee-undervolt-stress-*.log`.
- Guard log shows configured GPUs, `guard starting`, `guard READY`; no
  `EMERGENCY`. Services are active in this boot but **not enabled** for boot.
- No new Xid since install.

Try-mode reboot test (recommended): `sudo reboot` -> cards are stock again
(services are not enabled at boot). Re-run the try install or proceed to
persist only after clean soak results.

## Step 5 - Persist after validation (optional)

```bash
sudo bee-undervolt persist
```

`persist` enables and verifies the four boot units (`v100-vfe-undervolt`,
`v100-dual-protection`, `v100-dual-health`, `v100-deadman.timer`). Or run
`sudo ./install.sh ... --persist` to try, validate and enable only after
success. Confirm with `systemctl is-enabled` all four units, then reboot and
re-run `status`, `verify`, `stress --hard --seconds 300`, and check fan
duty/RPM and guard logs to confirm the boot path works.

## Operating notes

- **Stop guard for maintenance/benchmarking:**
  ```bash
  sudo systemctl stop v100-deadman.timer v100-deadman.service v100-dual-health.service
  ```
  The deadman treats a deliberately stopped guard (`inactive`/`deactivating`)
  as safe and does not fire; a crashed/`failed` guard unit still triggers it.
  Restart health and deadman timer together afterwards.
- **Clear an emergency latch:**
  ```bash
  sudo bee-undervolt emergency-clear
  ```
  Stops health/deadman, removes `/run/v100-guard/emergency.lock`, restores
  `POWER_CAP_W` on every GPU, restarts health + deadman timer. Inspect
  `/var/log/v100-emergency-latest.log` and `/var/log/v100-guard.log` first; a
  persistent fault will latch again.
- **Change offsets conservatively:** stay at +20/+35 until soak passes. To
  try a higher offset, rerun the try install with own dumps/payloads and new
  `--gpu0-offset` / `--gpu1-offset` (e.g. +50/+75), then `verify` +
  `stress --hard --seconds 300`; persist only after clean results. Never jump
  to +200/+300 because the vBIOS matched; those were our two cards only.
- **Config:** `/etc/v100/undervolt.conf` (template:
  `scripts/undervolt.conf.example`). Key settings: `GPU0_BDF`, `GPU0_PAYLOAD`,
  `GPU1_BDF`, `GPU1_PAYLOAD` (up to `GPU3`), `POWER_CAP_W=200`,
  `POWER_SAFE_W=100`, `ECC_ENFORCE=1`, `SM_CLOCK_LOCK=1380,1380`,
  `FAN_PATH=auto` (Fintek F71889A auto only; `skip`/`none`/`off` disables;
  explicit sysfs path for compatible manual control), `FAN_PWM=217`,
  `FAN_CHANNELS=3`, thermal tiers, `GPU_NAME_MATCH=V100`, `GPU_COUNT`,
  `STOP_UNITS`. Changes need `sudo bee-undervolt apply` (try) or `persist`.
- **Revert to stock:** try-only = `sudo reboot`. Persisted =
  `sudo bee-undervolt uninstall --yes` then `sudo reboot`. `uninstall` disables
  and stops all units and removes the modprobe block; it does not delete
  `/etc/v100` config/payloads.
- **Paths:** installed metadata `/etc/v100/bee-undervolt/payloads/`, generated
  payloads `/etc/v100/gpu*_*.bin`, stock hashes
  `/etc/v100/bee-undervolt/stock_hashes.json`, stress binary
  `/usr/local/libexec/bee-undervolt/bee_gpu_stress`, runtime state
  `/run/v100-guard/`.

## CLI quick reference

Run as root (`sudo`).

| Command | Behavior |
| --- | --- |
| `bee-undervolt status` | Config summary, service active/enabled state, emergency lock, heartbeat, GPU telemetry, stock hash presence |
| `bee-undervolt verify [--save-stock]` | Runs deterministic TC/FP64/HBM verify per GPU (+ extra HBM integrity passes) and compares UUID-keyed stock reference. `--save-stock` saves only if all GPUs verify (only on stock). Missing reference file warns (not a pass); unreadable or missing per-UUID reference fails |
| `bee-undervolt stress [--hard] [--seconds S] [--mem-mb M] [--allow-busy]` | Refuses if emergency lock present or busy GPUs (unless `--allow-busy`). Default 60 s, 512 MiB, `mix`. `--hard` = 6 phases `mix,tc,mem,mix,tc,mem` (3 under 6 s) with 2 GiB default. `--mem-mb 0`/omitted = default; negative rejected. Monitors ECC/retired/Xid/temp/telemetry/guard-lock every 0.5 s; exits 0 pass, 2 fail, 130 interrupted |
| `bee-undervolt apply [--force]` | Apply RAM override now via injector; works in try mode with units not enabled (starts them transiently, never enables). Pre-checks payload/BDF/GPUs/busy; nonzero if injection fails or guard/protection inactive |
| `bee-undervolt persist` | Enable and verify the four persistent boot units (idempotent; return 0/2) |
| `bee-undervolt autoconfig [--gpu0-offset N] [--gpu1-offset M] [--gpu0-dump F] [--gpu1-dump F] [--gpu0-payload F] [--gpu1-payload F]` | Validate/plan all GPUs, build payloads from own dumps when given (or auto-detected backups), copy explicit payloads, atomically write `/etc/v100/undervolt.conf`; defaults +20/+35; fail closed on unknown vBIOS/missing payload |
| `bee-undervolt emergency-clear` | Clear emergency lock, restore power cap, restart health + deadman timer; exits 2 on failure |
| `bee-undervolt uninstall --yes` | Disable/stop all boot services, remove modprobe block; requires `--yes`; exits 2 on failure |

## Failure handling

| Symptom | Action |
| --- | --- |
| `no payload` / `missing dump` / `unknown vBIOS` preflight error | Fail closed by design; nothing installed/changed. Never reuse another firmware's payload. Ask user for a full read-only vBIOS dump of that exact card; verify dump vBIOS matches `nvidia-smi`, pass `--gpu0-dump`/`--gpu1-dump` or place at `/etc/v100/gpuN_vbios_backup.rom`. For unknown VFE layout, derive externally with upstream tools |
| `build_vfe_payload.py` errors (vBIOS mismatch, bad offset, bad dump) | Stop. Confirm `--vbios` equals `nvidia-smi` vBIOS version of that card, offset is a positive integer, dump is a full ROM for that exact card. Do not bypass the check |
| GPU compute processes active | Stop workloads; use `--no-apply` while busy. Do not force unless the user confirms |
| `nvcc not found` / `missing ... bee_gpu_stress` | Installer does not apply the undervolt and exits 1. Install CUDA toolkit matching driver and re-run `sudo ./install.sh ...` (try) or `--persist` (after success). `--force` skips verification (risky, not recommended) |
| `verify` says no stock reference hashes / `[no-reference]` | Reference never recorded (or lacks this GPU UUID). Restore stock, `sudo bee-undervolt verify --save-stock`, reinstall/try and verify. Never save while undervolted |
| `verify` unreadable reference / exits 2 without MISMATCH | Corrupt reference JSON or missing GPU UUID alongside others. Restore stock, re-record `verify --save-stock` |
| `verify` `MISMATCH` / hash mismatch | Silent wrong results. Run `sudo bee-undervolt uninstall --yes && sudo reboot`; report hashes/GPU/vBIOS. Do not persist this offset; lower offset later |
| Stress failure (ECC/Xid/temp/memory) | Guard stays in control. Do not raise offsets. Inspect `/var/log/bee-undervolt-stress-*.log`, guard logs, ECC counters; revert to stock or lower offset one step |
| `stress` says `emergency lock present` | Inspect emergency/guard logs and ECC counters; fix/revert; only then `sudo bee-undervolt emergency-clear` before stress |
| `status` shows `emergency.lock: PRESENT` | Inspect `/var/log/v100-emergency-latest.log`, `/var/log/v100-guard.log`, `nvidia-smi -q -d ECC,PAGE_RETIREMENT`. Persistent hardware fault -> revert to stock; clear only after fixing cause |
| `--no-apply --persist` rejected | By design: no-apply cannot persist. Run try install first, validate, then `persist` or rerun with `--persist` |
| `--gpu0-payload` and `--gpu0-dump` both given | Invalid combination | Pick one source per GPU (`--gpuN-dump` or `--gpuN-payload`, not both) |
| Fan discovery failed during `--fan-discover` | Probe refused (emergency lock/hot GPU) or update failed | Installer warns and continues with `FAN_PATH=auto` (guard skips if no F71889A). Inspect `v100-fan-max.sh --discover --dry-run`, fix issue, rerun `--discover`; set `FAN_PATH=skip` if unsupported |
| Guard/service inactive | `systemctl status <unit> --no-pager`, `journalctl -u <unit> -b`, logs. Repair with `sudo ./install.sh --no-apply` (guard transient only) or full try with nvcc |
| Deadman does not fire after guard stop | Expected: deadman skips only when `v100-dual-health.service` is deliberately stopped (`inactive`/`deactivating`). A `failed` guard still triggers it |
| Fan control skipped / `no fan controller` | Expected on boards without Fintek F71889A. Run fan discovery, set `FAN_PATH` manually if supported, else `FAN_PATH=skip` and warn user; V100 cards are passive, keep chassis cooling and check temps |
| Service/config problems | `sudo ./install.sh --no-apply` repairs units/config (guard transient; does not apply or persist) |

## Repo layout

```
install.sh                       one-command try/persist installer and payload builder driver
tools/build_vfe_payload.py       local RAM payload generator from the user's own vBIOS dump
scripts/bee-undervolt            CLI (installed to /usr/local/sbin, symlink /usr/local/bin)
scripts/v100-guard.py            boot guard (configuration, thermal tiers, ECC/Xid watcher)
scripts/v100-deadman.py          heartbeat deadman (skips only deliberate guard stop)
scripts/v100-vfe-undervolt.sh    boot RAM vBIOS injector (per-GPU registry keys)
scripts/v100-fan-max.sh          fan helper (Fintek F71889A / configured path)
scripts/undervolt.conf.example   config template
scripts/systemd/                 protection/health/deadman service + timer units
scripts/stress/bee_gpu_stress.cu deterministic verify + hard concurrent stress binary
scripts/stress/                  legacy ladder/verify kernels and helper scripts
payloads/README.md               payload format, local build instructions, reference hashes (no binaries)
payloads/manifest.tsv            metadata/SHA-256 for our tested reference payloads only (no binaries)
docs/TECHNICAL.md                VFE mechanism, offsets, guard, installer and validation details
docs/TROUBLESHOOTING.md          common errors and fixes
assets/undervolta.png            hero infographic
assets/v100-gpu.png              passive V100 illustration + callouts
assets/install-flow.png          try-before-boot install flow
assets/guard-flow.png            opt-in boot guard + deadman architecture
assets/stress-matrix.png         verify hashes + stress phases + safety envelope
scripts/make_undervolta_infographic.py  generates assets/undervolta.png
scripts/make_under_volta_assets.py      generates the four supporting visuals
LICENSE                          MIT + Anthropic/Claude exclusion
```
