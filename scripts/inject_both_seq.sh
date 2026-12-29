#!/bin/bash
set -e
P0="$1"; P1="$2"
sudo systemctl stop v100-dual-health.service v100-dual-protection.service v100-deadman.timer nvidia-persistenced.service 2>/dev/null || true
sleep 1
for m in nvidia_drm nvidia_modeset nvidia_uvm nvidia; do sudo rmmod $m 2>/dev/null || true; done
if lsmod | grep -qE '^nvidia'; then echo STILL_LOADED; exit 1; fi
for b in 0000:02:00.0 0000:03:00.0; do
  if [ -e /sys/bus/pci/devices/$b ]; then echo 1 | sudo tee /sys/bus/pci/devices/$b/remove >/dev/null; fi
done
sudo modprobe nvidia
sleep 1
echo "-- write GPU0 payload to global registry --"
sudo sh -c "{ printf 'vbios='; cat '$P0'; } > /proc/driver/nvidia/registry"
echo 1 | sudo tee /sys/bus/pci/devices/0000:00:02.0/rescan >/dev/null
sleep 3
nvidia-smi -L
nvidia-smi -i 0 --query-gpu=index,vbios_version,clocks.max.sm --format=csv,noheader
echo "-- rewrite global registry with GPU1 payload --"
sudo sh -c "{ printf 'vbios='; cat '$P1'; } > /proc/driver/nvidia/registry"
echo 1 | sudo tee /sys/bus/pci/devices/0000:00:03.0/rescan >/dev/null
sleep 3
sudo nvidia-smi -pl 200 >/dev/null 2>&1 || true
sudo systemctl start v100-deadman.timer 2>/dev/null || true
sudo systemctl restart v100-dual-health.service v100-dual-protection.service
sleep 5
nvidia-smi --query-gpu=index,pci.bus_id,vbios_version,power.limit,clocks.max.sm --format=csv,noheader
