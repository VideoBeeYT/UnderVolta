#!/bin/bash
set -e
PAYLOAD="$1"
sudo systemctl stop v100-dual-health.service v100-dual-protection.service v100-deadman.timer nvidia-persistenced.service 2>/dev/null || true
sleep 1
for m in nvidia_drm nvidia_modeset nvidia_uvm nvidia; do sudo rmmod $m 2>/dev/null || true; done
if lsmod | grep -qE '^nvidia'; then echo STILL_LOADED; exit 1; fi
if [ -e /sys/bus/pci/devices/0000:03:00.0 ]; then echo 1 | sudo tee /sys/bus/pci/devices/0000:03:00.0/remove >/dev/null; else echo 'GPU1 already removed'; fi
sudo modprobe nvidia
sleep 1
nvidia-smi -i 0 --query-gpu=index,vbios_version --format=csv,noheader >/dev/null
sudo sh -c "{ printf 'vbios='; cat '$PAYLOAD'; } > /proc/driver/nvidia/registry"
echo 1 | sudo tee /sys/bus/pci/rescan >/dev/null
sleep 4
sudo nvidia-smi -pl 200 >/dev/null 2>&1 || true
sudo systemctl start v100-deadman.timer 2>/dev/null || true
sudo systemctl restart v100-dual-health.service v100-dual-protection.service
sleep 5
nvidia-smi --query-gpu=index,pci.bus_id,vbios_version,power.limit,clocks.max.sm --format=csv,noheader
