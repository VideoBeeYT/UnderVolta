#!/bin/bash
# Inject distinct per-GPU vBIOS payloads via per-GPU registry (requires nvidia-modeset/drm blocked while loading nvidia)
set -e
P0="$1"; P1="$2"
sudo systemctl stop v100-dual-health.service v100-dual-protection.service v100-deadman.timer nvidia-persistenced.service 2>/dev/null || true
sleep 1
for m in nvidia_drm nvidia_modeset nvidia_uvm nvidia; do sudo rmmod $m 2>/dev/null || true; done
if lsmod | grep -qE '^nvidia'; then echo STILL_LOADED; exit 1; fi
if [ ! -f /etc/modprobe.d/zz-temp-block-nv-kms.conf ]; then
  printf 'install nvidia-modeset /bin/true\ninstall nvidia-drm /bin/true\n' | sudo tee /etc/modprobe.d/zz-temp-block-nv-kms.conf >/dev/null
fi
sudo modprobe nvidia
sleep 2
for b in 0000:02:00.0 0000:03:00.0; do [ -e /proc/driver/nvidia/gpus/$b/registry ] || { echo "missing per-gpu registry $b"; exit 1; }; done
sudo sh -c "{ printf 'vbios='; cat '$P0'; } > /proc/driver/nvidia/gpus/0000:02:00.0/registry"
sudo sh -c "{ printf 'vbios='; cat '$P1'; } > /proc/driver/nvidia/gpus/0000:03:00.0/registry"
sudo nvidia-smi -pl 200 >/dev/null 2>&1 || true
sudo systemctl start v100-deadman.timer 2>/dev/null || true
sudo systemctl restart v100-dual-health.service v100-dual-protection.service
sleep 5
nvidia-smi --query-gpu=index,pci.bus_id,vbios_version,power.limit,clocks.max.sm --format=csv,noheader
