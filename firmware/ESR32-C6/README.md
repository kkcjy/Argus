# Argus · ESP32-C6 数据链路

[板卡操作手册](../README.md)提供烧录和串口命令。[验收记录](../../STEP.md)区分已验证的单跳回传与多机位测试目标。

## 节点角色

| 模式 | 数据路径 | 启动方式 |
| --- | --- | --- |
| `camera` | Apollo → SPI → C6 → 父节点 | 自动入网，作为叶子节点 |
| `relay` | 发送本机视频，Mesh-Lite 同时转发下游流量 | 自动选择父节点 |
| `gateway` | UDP 端口 5004 → USB → 电脑 | 固定为第 1 层 |
| `debug` | Apollo → SPI → USB 直连诊断 | 等待主机发送 BOOT 命令 |

构建目标沿用 `meshvision`。各模式的镜像都叫 `meshvision.bin`。无线网络名沿用 `MeshVision-` 前缀和 AP MAC 的后三个字节。烧录时核对 USB 序列号，分析视频时使用 AP MAC，两个地址可能不同。

## 从 SPI 到 MP4

1. [Apollo](../APOLLO/Components/spi_link/Src/camera.c) 将一帧分成两个 804×352 的半幅，分别编码为 H.264。AV4T 和 AV4B 分片携带同一帧的序号和采集时间。
2. [C6 主程序](main/main.c)检查 SPI 传输长度、填充和 CRC。[打包器](main/video.c)将毫秒时间乘以 90 得到 90 kHz RTP 时间戳。上下半幅分别维护 RTP 序号。
3. SSRC 的低字节为 0 时表示上半幅，为 1 时表示下半幅。`RM` 扩展携带 6 字节 AP MAC、4 字节启动会话编号和 2 字节半幅内包序号。网关将视频和节点状态封装为 `RMU1` 串口消息。
4. [电脑端](../../host/meshvision.py)按 AP MAC 和会话编号分流，在每路内部按时间戳配对。只有上下半幅都完整的帧才进入录像。Ctrl+S 保存所有会话的原始数据，并为有完整帧的会话导出 MP4。

## 如何核对录像

- 在 `nodes.csv` 中比较相机的 `parent` 和网关或中继的 `mac`，核对实际路径。只有网关心跳时，无法单凭该记录判断相机是否完成上电。
- 查看 `summary.json` 的 `streams`。同一设备重启后通常会出现新的会话编号。重新打开串口时，先排除旧会话缓存。
- 在各会话的 `delivery.csv` 中查看帧时间戳、主机首末收包时间和重组结果。各相机时钟独立。跨机位对齐需另行校准，不能直接比较帧号。

## 离线回归

从仓库根目录运行，使用 Linux 虚拟串口，无需连接板卡。第一项需要 C 编译器和带 libx264 的 FFmpeg，第二项还需要 PyQt5 和 ffprobe。

```bash
python3 -B firmware/ESR32-C6/tests/mesh.py
python3 -B firmware/ESR32-C6/tests/preview.py
```

第一项覆盖多源重组、重复包、缺包和串口重连。第二项验证预览保存、各路 MP4 的分辨率及解码帧数，并检查普通关闭会清理临时目录。
