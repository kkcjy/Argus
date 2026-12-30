#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cc -std=gnu11 -I Drivers/vd55g1 -I Components/spi_link/Inc \
    tests/camera_fault_test.c Drivers/vd55g1/vd55g1.c -o "$tmp/sensor"
"$tmp/sensor"
# Replace device headers only. Use the production task and retry policy.
for header in board_sensor board_csi board_bus cmsis_os2 dcmipp dpt_codec \
              frame_stream i2c spi vd55g1_stm32 apollo_h264; do
    touch "$tmp/$header.h"
done
cc -std=gnu11 -I "$tmp" -I Components/spi_link/Inc -I Components/spi_link/Src \
    tests/camera_task_test.c -o "$tmp/task"
for scenario in {0..13}; do
    timeout 3 "$tmp/task" "$scenario"
done
