# Argus · Shared by FLASH-C6.sh, FLASH-APOLLO.sh and FLASH-CF.sh. Requires usbipd-win 5.x for WSL.
usb_devices() {
    local dev
    for dev in /sys/bus/usb/devices/*; do
        [[ -r $dev/idVendor && -r $dev/idProduct ]] || continue
        if [[ $(cat "$dev/idVendor"):$(cat "$dev/idProduct") =~ $USB_IDS ]]; then
            echo "$dev"
        fi
    done
}

usb_windows() {
    local state
    command -v usbipd.exe >/dev/null || { echo '未找到 usbipd.exe，请检查 usbipd-win 和 WSL PATH。' >&2; return 1; }
    state=$(usbipd.exe state) || { echo '无法查询 Windows USB 设备，请检查 usbipd-win 和 WSL 互操作。' >&2; return 1; }
    python3 -c '
import json,re,sys
for dev in json.load(sys.stdin)["Devices"]:
    bus=dev.get("BusId")
    match=re.search(r"VID_([0-9A-F]{4})&PID_([0-9A-F]{4})",dev.get("InstanceId") or "",re.I)
    if not bus or not match: continue
    vidpid=":".join(match.groups()).lower()
    if re.fullmatch(sys.argv[1],vidpid):
        state="Attached" if dev.get("ClientIPAddress") else "Shared" if dev.get("PersistedGuid") else "Unshared"
        print(bus,state,vidpid,dev.get("Description",""))
' "$USB_IDS" <<<"$state"
}

usb_list() {
    usb_devices
    if command -v usbipd.exe >/dev/null; then usb_windows; fi
}

usb_select() {
    local rows matches
    rows=$(usb_windows) || return 1
    matches=$(awk -v b="$1" 'b=="" || $1==b' <<<"$rows")
    if [[ -z $matches || $matches == *$'\n'* ]]; then
        echo "找不到唯一匹配设备，请检查连接或指定正确的 --busid。" >&2
        return 1
    fi
    read -r USB_BUS USB_STATE USB_ID _ <<<"$matches"
    [[ $USB_BUS =~ ^[0-9]+-[0-9]+(\.[0-9]+)*$ ]] || return 1
    echo "$matches"
}

# Make the single matching device available in Linux, binding and attaching it via WSL if needed.
usb_prepare() {
    local bus=${1:-} local_devs i
    mapfile -t local_devs < <(usb_devices)
    if [[ -z $bus && ${#local_devs[@]} -eq 1 ]]; then return 0; fi
    if [[ ${#local_devs[@]} -gt 1 ]]; then
        echo "Linux 中有多个匹配设备，请只保留目标设备后再烧录。" >&2
        return 1
    fi
    usb_select "$bus" || return 1
    if [[ $USB_STATE != Attached && ${#local_devs[@]} -gt 0 ]]; then
        echo '已有同类设备在 Linux 中，请先确认目标。' >&2
        return 1
    fi
    if [[ $USB_STATE == Unshared ]]; then
        echo "首次共享 $USB_BUS，Windows 可能请求管理员权限。"
        powershell.exe -NoProfile -NonInteractive -Command \
            "\$ErrorActionPreference='Stop'; \$p=Start-Process -FilePath (Get-Command usbipd.exe).Source -ArgumentList 'bind','--busid','$USB_BUS' -Verb RunAs -Wait -PassThru; exit \$p.ExitCode" || {
            echo "共享失败。可在管理员 PowerShell 执行 usbipd bind --busid $USB_BUS" >&2
            return 1
        }
        usb_select "$USB_BUS" || return 1
        [[ $USB_STATE != Unshared ]] || return 1
    fi
    if [[ $USB_STATE != Attached ]]; then
        if ! usbipd.exe attach --wsl --busid "$USB_BUS"; then
            [[ $USB_STATE == Shared ]] || return 1
            echo "设备 $USB_BUS 被 Windows 占用，使用 --force 重新共享（可能请求管理员权限）。"
            powershell.exe -NoProfile -NonInteractive -Command \
                "\$ErrorActionPreference='Stop'; \$p=Start-Process -FilePath (Get-Command usbipd.exe).Source -ArgumentList 'bind','--force','--busid','$USB_BUS' -Verb RunAs -Wait -PassThru; exit \$p.ExitCode" || {
                echo "强制共享失败。可在管理员 PowerShell 执行 usbipd bind --force --busid $USB_BUS" >&2
                return 1
            }
            usbipd.exe attach --wsl --busid "$USB_BUS" || return 1
        fi
    fi
    for i in {1..50}; do
        mapfile -t local_devs < <(usb_devices)
        if [[ ${#local_devs[@]} -eq 1 && $(cat "${local_devs[0]}/idVendor"):$(cat "${local_devs[0]}/idProduct") == "$USB_ID" ]]; then
            return 0
        fi
        sleep .2
    done
    echo "WSL 未能确认设备 $USB_BUS。请检查 USB 占用及连接状态。" >&2
    return 1
}
