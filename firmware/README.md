# Argus · 板卡操作

从仓库根目录执行。两个入口均按脚本自身位置寻找工程。固件源码和构建依赖按板隔离，移植自 Chang-An f8a37f2。Apollo 保留 CubeIDE 工程及命令行所需文件，未迁入旧 GUI、个人环境、录像与旧构建缓存。

## 双板联调前的设备核对

**供电**　Power Deck V1.0 的供电图标明 USB 与电池输入二选一。相机板切换电源前先断开原电源。地面网关单独接电脑。板上 LED1 指示 VCOM_OUT 供电，不能据此判断摄像头是否出帧。

**设备身份**　当前台架的网关 USB 序列号为 `90:DA:72:15:FA:74`，相机为 `90:DA:72:15:FA:AC`。先用 `ls -l /dev/serial/by-id/` 核对目标。Windows 的 USB 总线编号可能变化，记录 C6 的 USB Serial/JTAG 与 Apollo 的 ST-Link，避免混用。C6 在下载模式时不会输出业务视频。确认原固件与恢复方式前，不同时更新两块板。

## ESP32-C6

角色、协议和离线测试见 [Argus C6 数据链路](ESR32-C6/README.md)。固件名称沿用 `meshvision.bin`，不同角色会使用相同的输出文件名。烧录前同时核对目标板和 `--mode`。

[FLASH-C6.sh](FLASH-C6.sh) 会编译并烧录 C6。用 --mode 指定角色：debug 等待 BOOT 0 后直接输出视频；gateway 是与主机直连、不带摄像头的地面网关（Mesh 根节点）；relay 带摄像头并中继下游节点，可多层；camera 只带摄像头（Mesh 叶子节点，不接收下游）。除 debug 外均上电自启。当前没有指定 Mesh 层级的参数：gateway 固定为 Level 1，relay 和 camera 由 Mesh-Lite 自动选择父节点和层级。使用 ESP-IDF 6.1.1。

烧录前请先退出预览、直连采集和串口监视器。要保留本次画面，请点“保存并关闭”。预览会自动重连，仅重新插拔 USB 可能仍会占用串口。安装了 `fuser` 时，脚本会在烧录前检查占用并列出进程号。

用 --busid 指定 Windows USB 总线号；不写时使用唯一的 C6 设备。以下 i-j 是示例。

```bash
./firmware/FLASH-C6.sh --mode gateway --busid i-j
```

所有实验板使用同一批次构建。保持 ESR32-C6/main/lab_key.h 私有并保留副本。迁移后已沿用旧密钥。

## 桌面实时预览

从仓库根目录运行。需要图形桌面、FFmpeg、Python PyQt5。网关已烧录并挂载时直接执行，无需重新烧录。请勿同时打开多个预览窗口读取同一串口。

```bash
python3 -B host/meshvision.py
```

省略子命令默认启动 `preview`。程序会自动扫描串口并识别 gateway 网关，无需手动填写 `--port`；检测失败或存在歧义时会列出候选串口，再用 `--port` 指定。

默认显示首个视频源。鼠标停在按钮上会显示功能和快捷键。空格暂停，S 保存 804×704 原图，F11 切换全屏，+ 和 - 缩放，0 适应窗口，1 显示原始大小。可追加 `--mac 90da7215faad` 选择指定 AP（也接受带冒号写法）。窗口显示帧率、视频源、跳数、父节点和信号强度。Q 关闭，Esc 优先退出全屏。

预览从启动时开始在 `host/data/.preview-*` 临时记录所有视频源，请留意磁盘空间。暂停和 `--mac` 只影响显示。点击 **保存并关闭** 或按 Ctrl+S，程序会保存整段采集并在终端打印路径。保存内容包括 MP4、上下半幅 H.264、原始 RTP、节点记录和统计文件。窗口关闭后请等待终端完成导出。普通关闭（窗口 ×、Q 或非全屏下的 Esc）会删除本次临时采集，已保存的截图不受影响。

## 数据目录

截图、直连和无线采集统一放到 `host/data/YYYY-MM-DD-HH-MM/`，使用电脑本地时间。无线预览保存时打印路径，默认子目录为 `preview`。直连采集启动时打印路径，默认子目录为 `capture`。同一分钟重名时追加 -02、-03。可用 --out 指定子目录名，不接受绝对路径。截图文件名包含秒和微秒。数据目录已由 Git 忽略。

## Wi-Fi 回传

**一块地面网关，多块通用机载板。** 已烧录相同版本和正确角色时，直接运行预览即可。首次部署或升级反馈协议时，先更新网关，再逐个更新机载板。使用同一份实验密钥，保持 WSL 只挂载当前目标 C6。下列命令从仓库根目录执行，分别把 `i-j` 换成目标板的实际总线号。

地面板只执行这一条。

```bash
./firmware/FLASH-C6.sh --mode gateway --busid i-j
```

每块需要自动选父并允许其他节点接入的机载板执行这一条。

```bash
./firmware/FLASH-C6.sh --mode relay --busid i-j
```

如果某机位只能作为叶子，将该板命令中的 `relay` 换成 `camera`。省略 `--mode` 会进入直连调试模式。接收时电脑只连接地面板，按[桌面实时预览](#桌面实时预览)启动并保存录像。

### 录像文件

每个视频源按设备和启动会话分别归档。仅有一个会话收到完整帧时生成 `video.mp4`，多个会话时生成 `<设备标识>-<会话编号>.mp4`。FFmpeg 将两幅 804×352 图像上下拼接，用 libx264 编码成 804×704 视频。播放采用完整帧的平均帧率，逐帧时间间隔以 `delivery.csv` 为准。

找不到 MP4 时，先看终端打印的目录和 `summary.json` 中的 `complete`。完整帧为 0 时不会生成 MP4。若已有完整帧但导出报错，检查 FFmpeg 的 libx264 支持，原始数据仍在归档目录。

### 链路诊断

只需电脑连接 gateway。gateway 监听 UDP 192.168.101.1:5004。飞行节点自动选择父节点，当前最大层级 4（含网关），relay 可多层转发，camera 不接收下游。推断的上行路径写入 paths.csv，节点状态写入 nodes.csv，按 parent 对照其他节点的 mac 追踪路径。passed 和 drops 是固件本地计数，底层中继转发不计入 passed。gateway 重启后接收器会重试原路径，WSL 若失去设备挂载需重新 attach。

| 现象 | 核对方法 |
| --- | --- |
| 只有网关状态 | 确认机载板的角色、供电和密钥。检查沿途是否有可接入的 relay。仅有网关心跳无法定位相机启动阶段。 |
| 有机载心跳但无完整帧 | 对比源端 passed 是否增长。长期不变时检查 Apollo 和 SPI，持续增长时再查网关计数与 delivery.csv 的缺片记录。 |
| 画面变慢 | 查看源端 UART 的发送份额变化和网关 drops，结合各源完整帧率排查无线拥塞与 USB 堵塞。 |
| 路径暂时不完整 | 查看[路径状态定义](ESR32-C6/README.md#路径状态)，比较后续心跳和视频帧，避免凭单行记录判断断链。 |

每个设备和启动会话独立保存上下半幅、delivery.csv。summary.json 汇总完整帧、不完整帧和可观察的 RTP 序号空洞，实际帧率以接收时间和帧计数为准。新协议要求网关、视频源和接收端一起更新。

离线回归测试运行 `python3 -B firmware/ESR32-C6/tests/mesh.py`，需 cc、FFmpeg 和 Linux 虚拟串口。安装 PyQt5 后，运行 `python3 -B firmware/ESR32-C6/tests/preview.py` 可离线测试预览保存和普通关闭。

## Apollo STM32N6

Argus 图传使用 [VD55G1 适配层](APOLLO/Drivers/vd55g1-port/README.md)和 AV4 输出。历史资料包括 [SPI 帧流设计](APOLLO/docs/spi-frame-service-design.md)和 [VD55G1 移植调研](APOLLO/docs/vd55g1-port-research.md)。以本节命令和当前源码为准。

[FLASH-APOLLO.sh](FLASH-APOLLO.sh) 默认会签名并写板。只编译必须加 --build-only。需要自定义工具路径时参考 APOLLO/.env.example，私有配置放 APOLLO/.env。外部 NOR 加载器在 APOLLO/loaders/。

```bash
./firmware/FLASH-APOLLO.sh --help
./firmware/FLASH-APOLLO.sh VD55G1 --video --h264 --build-only
```

保留已跑通的 AV4 板时无需重刷。仅在确认目标 ST-Link 和待写入镜像后选择一条。下列命令会写入 FSBL 与 Appli。

```bash
./firmware/FLASH-APOLLO.sh VD55G1 --video --h264
./firmware/FLASH-APOLLO.sh VL53L9 --video
```

第一条产生 804×704 AV4 视频，与当前主机接收器配套。第二条是深度视频，不能用 AV4 接收程序解码。C6 与 ST-Link 是两个独立 USB 设备。


## 单板数据路径

Apollo 为 SPI 主机，C6 为 SPI2 从机。沿用现有接线，模式 0，C6 侧 SCK GPIO6、MOSI GPIO7、低有效 CS GPIO4，MISO 未连接。线上一次 14920 字节，去掉两个对齐字节后 USB 输出 14918 字节。C6 会检查长度、CRC 与末尾对齐字节，异常帧直接丢弃并计入 drops。VD55G1 的 AV4 每次曝光分为两个独立 IDR，各自最多 7 片。

只有 debug 模式等待启动命令。原有 Apollo 继续使用 AV4 输出时，进入本地联调步骤后才运行下列命令。省略 `--port` 时会自动选择非网关串口，有多块板时再用 `--port` 指定。

```bash
python3 -B host/meshvision.py capture 20
```

示例采集 20 秒，可换成任意正数，省略时默认 20 秒。直连诊断保存 AV4 采集文件，不自动导出无线预览的 MP4。raw 会发送 BOOT 0。旧 C6 若已运行 Y5 控制台固件则加 `--mode y5`，只读已有记录。检查 capture.json、frames.csv、input.bin 和按序号配对的上下半幅文件。完整包计数不能替代目视确认。没有输入时先检查启动模式、端口和供电，再查 SPI。CRC 错误与缺片分开记录。

## WSL 共享与挂载

以下命令从 firmware/ 执行。Apollo 烧录前可用 --list-ports 核对 ST-Link 总线号。两个脚本共用 USB-WSL.sh，Windows 端使用 usbipd-win 5.x。烧录会自动处理共享与挂载，首次共享可能出现 Windows 管理员确认窗口。

```bash
./FLASH-APOLLO.sh --list-ports
```

设备挂载期间 Windows 程序无法直接使用它。用完可在 PowerShell 执行 `usbipd detach --busid i-j`，其中 i-j 换成实际总线号。关闭串口和调试会话后再切换归属。

同时连接多块 C6 时，先断开 WSL 中上一块板，再用 --busid 指定目标（i-j 为示例）。烧录 Apollo 时只保留一个可见的 ST-Link。两个脚本的 --help 与文件头说明同步。
