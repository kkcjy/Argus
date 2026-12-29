#!/usr/bin/env bash
# Argus · Crazyflie 2.1 Brushless（CF21BL）｜通过 Crazyradio PA 烧录 STM32 主板
#
#   ./FLASH-CF.sh                       清理、配置、并行编译并通过 PA 烧录
#   ./FLASH-CF.sh --build-only          只编译，不查询或挂载 USB
#   ./FLASH-CF.sh --list-ports          列出 Linux / Windows 中的 Crazyradio
#   ./FLASH-CF.sh --uri radio://0/80/2M/E7E7E7E701   通过实际飞控 URI 热启动
#   ./FLASH-CF.sh --no-build --busid 3-1             复用上次编译的镜像
#
#   --busid i-j     Windows 无线棒总线号，省略时自动选择唯一设备
#   --uri URI       cfclient 中的 radio://0/信道/速率[/十六进制地址]
#   --jobs N        并行编译任务数，默认使用 nproc
#   --help, -h      显示本说明
#
# 烧录前拆桨并退出 cfclient。上面的总线号和 URI 均为示例。
# 不传 --uri 时使用冷启动。看到 cfloader 的 Restart 提示后，让目标机进入
# Bootloader 模式。此时无线范围内只能有一架飞机处于该模式。
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
board="$here/crazyflie-firmware-argus"
USB_IDS='^1915:7777$'
source "$here/common/USB-WSL.sh"

usage() { awk 'NR==1{next} /^set -euo pipefail/{exit} {sub(/^# ?/,""); print}' "$here/FLASH-CF.sh"; }
fail() { echo "FLASH-CF  $*" >&2; exit 1; }
bad_arg() { echo "$*。请用 --help 查看用法。" >&2; exit 2; }

build=1 flash=1 list=0 bus= uri= jobs=
while (($#)); do
    case "$1" in
        --help|-h) usage; exit 0 ;;
        --list-ports) list=1 ;;
        --build-only) flash=0 ;;
        --no-build) build=0 ;;
        --jobs|-j) jobs=${2:?缺少并行任务数}; shift ;;
        --busid) bus=${2:?缺少 BUSID}; shift ;;
        --uri) uri=${2:?缺少飞控 URI}; shift ;;
        *) bad_arg "未知参数 $1" ;;
    esac
    shift
done
((build || flash)) || bad_arg "--build-only 与 --no-build 不能同时使用"
[[ -z $jobs || $jobs =~ ^[1-9][0-9]*$ ]] || bad_arg "--jobs 需要正整数"
[[ -z $bus || $bus =~ ^[0-9]+-[0-9]+(\.[0-9]+)*$ ]] || bad_arg "无效的 --busid"
# Only accept radio URIs safe to pass through the nested Makefile recipe.
if [[ -n $uri ]]; then
    [[ $uri =~ ^radio://0/([0-9]{1,3})/(250K|1M|2M)(/[[:xdigit:]]{10})?$ ]] ||
        bad_arg "请填写 radio://0/信道/速率[/10位地址]"
    ((10#${BASH_REMATCH[1]} <= 125)) || bad_arg "信道范围为 0 到 125"
fi
if [[ -n ${WSL_DISTRO_NAME:-} ]]; then
    export PATH="$PATH:/mnt/c/Program Files/usbipd-win:/mnt/c/Windows/System32/WindowsPowerShell/v1.0"
fi
if ((list)); then
    mapfile -t radios < <(usb_devices)
    for dev in "${radios[@]}"; do
        echo "$dev  1915:7777  $(cat "$dev/product" 2>/dev/null || true)"
    done
    windows=
    if command -v usbipd.exe >/dev/null; then windows=$(usb_windows); fi
    if [[ -n $windows ]]; then
        echo "$windows"
    elif ((${#radios[@]} == 0)); then
        echo '未发现 Crazyradio PA（1915:7777）。'
    fi
    exit 0
fi

[[ -f $board/configs/cf21bl_defconfig && -f $board/src/modules/src/bee_uart2bee/argus.c ]] ||
    fail '缺少 Argus 飞控工程，请按 firmware/README.md 初始化飞控子模块。'
cd "$board"
# Keep a second invocation from replacing the image while cfloader is using it.
exec 9<.
flock -n 9 || fail '已有主板编译或烧录任务在运行。'
unset KBUILD_OUTPUT KBUILD_SRC KCONFIG_CONFIG PROG PLATFORM
export CLOAD=1
image=build/cf21bl.bin
manifest=build/argus.sha256
if ((build)); then
    jobs=${jobs:-$(nproc)}
    echo "==== CF21BL · make clean → make cf21bl_defconfig → make -j$jobs ===="
    make clean
    make cf21bl_defconfig
    make -j"$jobs"
fi

[[ -s $image && -s build/.config ]] || fail '缺少 CF21BL 镜像或配置，请重新编译。'
for option in PLATFORM_CF21BL MOTORS_REQUIRE_ARMING MOTORS_ESC_PROTOCOL_DSHOT MOTORS_DSHOT_PWM_300KHZ DECK_FLOW; do
    grep -Fxq "CONFIG_$option=y" build/.config || fail "飞控配置不符合预期，缺少 $option"
done
grep -Fxq '# CONFIG_DECK_LOCO is not set' build/.config || fail '飞控配置中仍启用了 Loco Deck。'
if ((build)); then
    sha256sum "$image" build/.config > "$manifest"
else
    [[ -f $manifest ]] && sha256sum "$image" build/.config | cmp -s - "$manifest" ||
        fail '镜像或配置与上次构建不一致，请去掉 --no-build 重新编译。'
fi
echo "CF21BL  $board/$image  ($(stat -c %s "$image") bytes)"
((flash)) || exit 0

# The base Conda environment may also contain an unrelated package named cfloader.
loader="$HOME/anaconda3/envs/Crazyflie/bin/cfloader"
if [[ ! -x $loader ]]; then loader=$(type -P cfloader || true); fi
[[ -x $loader ]] || fail '找不到 cfloader，请在 Crazyflie Python 环境安装 cfclient。'
export ARGUS_CFLOADER="$loader"
usb_prepare "$bus" || fail 'Crazyradio PA 未就绪，请用 --list-ports 核对无线棒。'
mapfile -t radios < <(usb_devices)
((${#radios[@]} == 1)) || fail 'Linux 中需要恰好一个可用的 Crazyradio。'
echo "Crazyradio  ${radios[0]}  $(cat "${radios[0]}/product" 2>/dev/null || true)"
cmds=
if [[ -n $uri ]]; then
    echo "热启动目标  $uri"
    cmds="-w $uri"
else
    echo '冷启动 · 看到 Restart 提示后，只让目标飞机进入 Bootloader 模式。'
fi
echo "==== make cload · STM32 · $loader ===="
exec make cload PROG=cf21bl 'CLOAD_SCRIPT="$$ARGUS_CFLOADER"' "CLOAD_CMDS=$cmds" CLOAD_ARGS=
