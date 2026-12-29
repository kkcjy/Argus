#!/usr/bin/env bash
# Argus · ESP32-C6 ｜在 firmware/ 目录执行。默认先 clean 再编译并烧录，模式默认 debug。
#
# 用法（i-j 仅为总线号示例）：
#   ./FLASH-C6.sh --help
#   ./FLASH-C6.sh [--mode debug|gateway|relay|camera] [--flight control|read-only|off] [--busid i-j] [--build-only]
#
# 模式：
#   debug    等待 USB 发送 BOOT 0 后直接输出视频（默认，不组网）
#   gateway  和主机直连的地面网关，不带摄像头（Mesh 根节点）
#   relay    通用机载节点，自动选父、发送本机视频并转发下游，推荐用于多机组网
#   camera   只带摄像头的飞行节点（Mesh 叶子，不接收下游）
#
# 参数：
#   --mode <模式>   节点角色，默认 debug
#   --flight       camera 和 relay 默认 control（双向），read-only 只收遥测，off 关闭飞控链路
#   --build-only   仅编译，不查询或挂载 USB
#   --busid i-j     Windows usbipd 的总线号，i-j 仅为示例；省略时使用唯一的 C6 设备
#   --help, -h      打印本说明
#
# 每块板只选一个角色。升级反馈协议时先更新 gateway，再依次更新机载板。
# gateway 固定为第 1 层。relay 和 camera 由 Mesh-Lite 自动选择父节点和层级。
# 核对 USB 序列号后再烧录，录像路径中的设备标识使用 AP MAC。
# 烧录前关闭预览、直连采集和串口监视器，避免其他进程读走烧录响应。
# 设备在 WSL 挂载期间由 Linux 使用；烧录完成后可在 PowerShell 执行 usbipd detach。
set -eo pipefail
root=$(cd "$(dirname "$0")" && pwd)
cd "$root/ESR32-C6"
USB_IDS='^303a:1001$'
source "$root/common/USB-WSL.sh"
usage() {
    awk 'NR==1{next} /^set -eo pipefail/{exit} {print}' "$root/FLASH-C6.sh"
}
bus= mode=debug flight= build_only=0
while (($#)); do
    case "$1" in
        --mode) mode=${2:?missing mode}; shift ;;
        --flight) flight=${2:?missing flight mode}; shift ;;
        --build-only) build_only=1 ;;
        --busid) bus=${2:?missing BUSID}; shift ;;
        --help|-h) usage; exit 0 ;;
        *) usage; exit 2 ;;
    esac
    shift
done
ports() {
    local dev path
    for dev in /sys/class/tty/ttyACM*; do
        [[ -e "$dev/device" ]] || continue
        path=$(readlink -f "$dev/device")
        while [[ $path == /sys/* && ! -f $path/idVendor ]]; do path=$(dirname "$path"); done
        if [[ -f $path/idVendor && $(cat "$path/idVendor") == 303a && $(cat "$path/idProduct") == 1001 ]]; then
            echo "/dev/$(basename "$dev")"
        fi
    done
}
if ! command -v idf.py >/dev/null; then
    set +e
    source "$HOME/.espressif/tools/activate_idf_v6.1.1.sh" >/dev/null 2>&1
    set -e
fi
case "$mode" in
    debug|gateway|relay|camera) ;;
    *) usage; exit 2 ;;
esac
case "$mode" in
    camera|relay) flight=${flight:-control} ;;
    gateway|debug) flight=${flight:-off} ;;
esac
if [[ $flight != off && $mode != camera && $mode != relay ]]; then
    echo '只有 camera 和 relay 支持飞控链路。' >&2
    exit 2
fi
case "$flight" in
    control)
        key="$root/.local/flight.key"
        if [[ ! -f $key || ! -r $key || $(stat -c %s "$key") != 32 ]]; then
            echo '需要与 Host 一致的 32 字节 firmware/.local/flight.key。请按 firmware/README.md 恢复或首次配对，或使用 --flight read-only。' >&2
            exit 1
        fi
        args=(-B build-flight-tx -DFLIGHT_LINK=ON -DFLIGHT_CONTROL=ON) ;;
    read-only) args=(-B build-flight-rx -DFLIGHT_LINK=ON -DFLIGHT_CONTROL=OFF) ;;
    off) args=(-B build -DFLIGHT_LINK=OFF -DFLIGHT_CONTROL=OFF) ;;
    *) usage; exit 2 ;;
esac
args+=(-DRM_MODE="$mode")
echo "C6 mode: $mode, flight: $flight"
if ((build_only)); then
    exec bash ./build.sh "${args[@]}" clean build
fi
usb_prepare "$bus" || exit 1
for i in {1..50}; do [[ -n $(ports) ]] && break; sleep .2; done
mapfile -t found < <(ports)
[[ ${#found[@]} == 1 ]] || { echo 'Linux 中需要恰好一个已挂载的 C6 设备。' >&2; exit 1; }
port=${found[0]}
[[ -r $port && -w $port ]] || { echo "Unavailable Espressif port: $port" >&2; exit 1; }
# 预览会自动重连，重新插拔 USB 不能保证串口已释放。
if command -v fuser >/dev/null && holders=$(fuser "$port" 2>/dev/null); then
    echo "$port 正被占用（PID:$holders）。请先关闭预览、采集或串口监视器，再重新烧录。" >&2
    exit 1
fi
echo "Using $port"
exec bash ./build.sh "${args[@]}" -p "$port" clean flash
