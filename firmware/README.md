# Argus · 板卡操作

从仓库根目录执行。三个烧录入口均按脚本自身位置寻找工程。固件源码和构建依赖按板隔离。

| 目标 | 烧录入口 | 连接 |
| --- | --- | --- |
| CF21BL 飞控主板 | [FLASH-CF.sh](FLASH-CF.sh) | Crazyradio PA |
| ESP32-C6 | [FLASH-C6.sh](FLASH-C6.sh) | USB Serial/JTAG |
| Apollo STM32N6 | [FLASH-APOLLO.sh](FLASH-APOLLO.sh) | ST-Link |

Apollo 和 C6 移植自 Chang-An f8a37f2。Apollo 保留 CubeIDE 工程及命令行所需文件，未迁入旧 GUI、个人环境、录像与旧构建缓存。

## CF21BL 飞控主板

[飞控源码](https://github.com/kkcjy/crazyflie-firmware-argus) 位于子模块 `firmware/crazyflie-firmware-argus`，基于 ZJU Bee 的 `346677dae131` 版本。首次克隆 Argus 后，先取回飞控和它的五个直接依赖。

```bash
git submodule update --init -- firmware/crazyflie-firmware-argus
git -C firmware/crazyflie-firmware-argus submodule update --init
```

### 编译和 PA 烧录

需要 GNU Make、ARM GCC、Python 3 和 Linux 的 `flock`。烧录优先使用 `~/anaconda3/envs/Crazyflie/bin/cfloader`，其次使用 PATH 里的 `cfloader`，由 `cfclient` 提供。

```bash
./firmware/FLASH-CF.sh --list-ports
./firmware/FLASH-CF.sh --build-only
```

默认按 `make clean`、`make cf21bl_defconfig`、`make -j"$(nproc)"`、`make cload` 执行。配置保留 Flow Deck、DShot 300 和显式解锁，关闭 Loco Deck。只写 STM32 的 `build/cf21bl.bin`。可用 `--jobs 8` 限制并行度，或用 `--no-build` 校验并复用上次脚本生成的镜像。

**冷启动**。先拆桨、关闭 cfclient，关掉目标机。运行 `./firmware/FLASH-CF.sh`，看到 `Restart the Crazyflie` 后长按目标机电源键约 3 秒，直到两只蓝灯闪烁。范围内只能有这一架飞机处于 Bootloader 模式。

**指定飞机热启动**。飞机开机且 PA 可正常连接时，用实际 cfclient 无线 URI 替换下例。`--busid` 选择无线棒，`--uri` 选择飞控。PA 的 USB ID 为 `1915:7777`，Linux 中已有唯一设备时可省略总线号。

```bash
./firmware/FLASH-CF.sh --uri radio://0/80/2M/E7E7E7E701 --busid 3-1
```

### 修改和同步子模块

外层 Git 记录飞控的提交号。改飞控前先在子模块切到 `argus` 分支，避免在分离的 HEAD 上提交。若当前检出的是旧版固定提交，先核对分支差异。完成测试后，在子模块里提交、推送，再在 Argus 里暂存 `firmware/crazyflie-firmware-argus` 并提交更新后的指针。其他机器拉取 Argus 后，再执行上面的两条初始化命令即可切到指定版本。

## 图传与飞控联调

### 第一步 · 只读遥测

飞控 UART2 使用 PA2 TX、PA3 RX，115200 8N1。按实物丝印暂用 C6 GPIO17 RX、GPIO16 TX，经 GPIO 矩阵映射到 UART1，接线待实测。可通过 `FLIGHT_RX`、`FLIGHT_TX` 覆盖。先拆桨、确认共地和电平，隔离 C6 TX，保留原版 ZJU 固件验证遥测。只读应用不发送指令，ROM 仍可能在 GPIO16 输出启动日志。

先更新 Gateway 以转发 AFT1，再换接机载板。首次只读验证需显式指定 `--flight read-only`。从仓库根目录分别执行以下命令，每次只连接目标板。

```bash
./firmware/FLASH-C6.sh --mode gateway
./firmware/FLASH-C6.sh --mode camera --flight read-only
```

打开 Host 底栏「飞控」，即使没有画面也能核对状态和视频/遥测连通性。旧版 Bee 类型 1、3 只提供状态，不支持解锁。面板和标准输出会显示视频、遥测与会话匹配状态；保存会话时，`flight.csv` 按机位和启动会话记录遥测，`control.csv` 记录实际发出的指令和 USB 写入结果。

### 第二步 · 控制链路

机载板可选 relay 或 camera。Host 和机载 C6 共用 32 字节密钥 `firmware/.local/flight.key`，Gateway 只转发。不要上传密钥或含密钥的固件。新环境应优先恢复原密钥，只有首次配对时才生成。

```bash
cd firmware/ESR32-C6
mkdir -p -m 700 ../.local
test -f ../.local/flight.key || (umask 077; python3 -c 'import secrets; open("../.local/flight.key","xb").write(secrets.token_bytes(32))')
../FLASH-C6.sh --mode camera
```

Argus 主板固件使用 Bee 类型 5 回传状态、类型 6 接收指令。C6 以 20 Hz 回传，Gateway 经 UDP 5004 沿 NAT 原路回复。HMAC-SHA256 覆盖消息、AP MAC、启动会话和一次性随机数。C6 和主板的有效期分别为 200 ms 和 250 ms。回执只确认软件是否接受指令。

点击「起飞」只需一次人工确认。Host 会先发送解锁指令，收到同一机位的解锁回执并复核同会话视频、有效遥测、Flow 初始化和高度后，才发送起飞指令；任一条件变化会取消起飞。控制期间锁定当前机位，禁止切换机位、暂停和关闭窗口，展开拓扑后点击其他机位也会被拦截。起飞目标 0.4 m，飞行中才显示位移和转向按钮，方向键参考 cfclient 十字布局：前/后/左/右围绕中心，下方为上升/下降和左转/右转；位移按估计坐标系每步 10 cm，转向每步 10°。Flow 初始化不代表定位可靠，系统没有全局定位或防撞能力。

**实机尚未验收。** 600 ms 未续约时，主板尝试降落，未起飞则请求上锁。更高优先级控制源可接管。紧急停机请求可能丢包，不能替代独立停机手段。先在无桨台架验证目标、回执、断链、重启、接管和多跳负载下的延迟。

### 离线测试

```bash
python3 -B firmware/ESR32-C6/tests/flight_board.py
python3 -B firmware/ESR32-C6/tests/pilot.py
```

飞控工程保留独立协议头以便单独构建。修改协议时同步更新 `common/flight_link.h`、飞控的 `src/modules/src/bee_uart2bee/flight_link.h` 和 Host 的 `host/flight.py`。第二项测试会比对两个头文件。

## 双板联调前的设备核对

**供电**　Power Deck V1.0 的供电图标明 USB 与电池输入二选一。相机板切换电源前先断开原电源。地面网关单独接电脑。板上 LED1 指示 VCOM_OUT 供电，不能据此判断摄像头是否出帧。

**设备身份**　当前台架的网关 USB 序列号为 `90:DA:72:15:FA:74`，相机为 `90:DA:72:15:FA:AC`。先用 `ls -l /dev/serial/by-id/` 核对目标。Windows 的 USB 总线编号可能变化，记录 C6 的 USB Serial/JTAG 与 Apollo 的 ST-Link，避免混用。C6 在下载模式时不会输出业务视频。确认原固件与恢复方式前，不同时更新两块板。

## ESP32-C6

每次运行 FLASH-C6.sh 都会先对当前模式的构建目录执行 `idf.py clean`，再编译或编译并烧录。`--build-only` 同样先清理。清理保留 SDK 配置，不擦除板上闪存。

角色、协议和离线测试见 [Argus C6 数据链路](ESR32-C6/README.md)。固件名称沿用 `meshvision.bin`，不同角色会使用相同的输出文件名。烧录前同时核对目标板和 `--mode`。

[FLASH-C6.sh](FLASH-C6.sh) 会编译并烧录 C6。用 --mode 指定角色：debug 等待 BOOT 0 后直接输出视频；gateway 是与主机直连、不带摄像头的地面网关（Mesh 根节点）；relay 带摄像头并中继下游节点，可多层；camera 只带摄像头（Mesh 叶子节点，不接收下游）。除 debug 外均上电自启。当前没有指定 Mesh 层级的参数：gateway 固定为 Level 1，relay 和 camera 由 Mesh-Lite 自动选择父节点和层级。使用 ESP-IDF 6.1.1。

`FLASH-C6.sh` 的 `camera` 和 `relay` 默认使用 `--flight control`（双向，输出到 `build-flight-tx/`），缺少有效密钥时停止。只接收遥测用 `--flight read-only`（`build-flight-rx/`），纯图传用 `--flight off`（`build/`）。`gateway` 和 `debug` 的本地飞控串口保持关闭。追加 `--build-only` 可只编译，不连接设备。直接调用 `build.sh` 时仍需显式设置飞控参数。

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

省略子命令默认启动 `preview`。可以先开预览再接网关。预览在后台等待网关心跳，自动识别后记住该网关的 AP MAC。拔插 USB 导致串口编号变化时，会重新寻找同一网关。多个网关并存时可用 `--port` 固定串口。串口连续 6 秒无数据时自动重连，断开时取消当前控制授权。

**单跳启动**　Camera 不依赖 Apollo 出帧即可尝试入网。未关联时约 5 秒后首次主动重搜，之后约每 10 秒重试，附加随机延迟。已关联但 Mesh 层级或 IP 地址未就绪时，约每 20 秒请求重新连接。网关、机载板和 Host 可以分别启动。上述时间是重试间隔，实际冷启动耗时和电池供电稳定性仍需上板验证。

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

用 `python3 -B firmware/ESR32-C6/tests/startup.py` 模拟 Host 先启动、网关晚到和 USB 重新枚举。离线回归测试运行 `python3 -B firmware/ESR32-C6/tests/mesh.py`，需 cc、FFmpeg 和 Linux 虚拟串口。安装 PyQt5 后，运行 `python3 -B firmware/ESR32-C6/tests/preview.py` 可离线测试预览保存和普通关闭。

## Apollo STM32N6

Argus 图传使用 [VD55G1 适配层](APOLLO/Drivers/vd55g1-port/README.md)和 AV4 输出。历史资料包括 [SPI 帧流设计](APOLLO/docs/spi-frame-service-design.md)和 [VD55G1 移植调研](APOLLO/docs/vd55g1-port-research.md)。以本节命令和当前源码为准。

[FLASH-APOLLO.sh](FLASH-APOLLO.sh) 默认会签名并写板。只编译必须加 --build-only。需要自定义工具路径时参考 APOLLO/.env.example，私有配置放 APOLLO/.env。外部 NOR 加载器在 APOLLO/loaders/。

```bash
./firmware/FLASH-APOLLO.sh --help
./firmware/FLASH-APOLLO.sh --build-only
```

保留已跑通的 AV4 板时无需重刷。请先确认目标 ST-Link 和待写入镜像。下列命令会写入 FSBL 与 Appli。

```bash
./firmware/FLASH-APOLLO.sh
```

固定输出 804×704 H.264 视频（AV4 封装），兼容旧命令中的 `VD55G1 --video --h264`。固件自动通过 I²C 配置 VD55G1，通过 MIPI CSI-2 接收图像。I²C 无法替代视频通道。C6 与 ST-Link 是两个独立 USB 设备。

采集超时（500 ms）或 CSI 出错时，Apollo 重新初始化采集链路。连续三次启动未能发送完整帧时，额外复位 I²C1 并重新选择相机通道。H.264 编码失败时重新创建编码器。主机在完整帧到达时检查 FFmpeg，若进程已退出或 3 秒没有解码输出，则用当前帧重启解码。恢复过程沿用 AV4 和原有网关心跳，无需切换格式。


## 单板数据路径

Apollo 为 SPI 主机，C6 为 SPI2 从机。沿用现有接线，模式 0，C6 侧 SCK GPIO6、MOSI GPIO7、低有效 CS GPIO4，MISO 未连接。线上一次 14920 字节，去掉两个对齐字节后 USB 输出 14918 字节。C6 会检查长度、CRC 与末尾对齐字节，异常帧直接丢弃并计入 drops。VD55G1 的 AV4 每次曝光分为两个独立 IDR，各自最多 7 片。

只有 debug 模式等待启动命令。原有 Apollo 继续使用 AV4 输出时，进入本地联调步骤后才运行下列命令。省略 `--port` 时会自动选择非网关串口，有多块板时再用 `--port` 指定。

```bash
python3 -B host/meshvision.py capture 20
```

示例采集 20 秒，可换成任意正数，省略时默认 20 秒。直连诊断保存 AV4 采集文件，不自动导出无线预览的 MP4。raw 会发送 BOOT 0。旧 C6 若已运行 Y5 控制台固件则加 `--mode y5`，只读已有记录。检查 capture.json、frames.csv、input.bin 和按序号配对的上下半幅文件。完整包计数不能替代目视确认。没有输入时先检查启动模式、端口和供电，再查 SPI。CRC 错误与缺片分开记录。

## WSL 共享与挂载

以下命令从 firmware/ 执行。可用 --list-ports 核对 ST-Link 和 Crazyradio 的总线号。三个脚本共用 [USB-WSL.sh](common/USB-WSL.sh)，Windows 端使用 usbipd-win 5.x。烧录会自动处理共享与挂载，首次共享可能出现 Windows 管理员确认窗口。

```bash
./FLASH-APOLLO.sh --list-ports
./FLASH-CF.sh --list-ports
```

设备挂载期间 Windows 程序无法直接使用它。用完可在 PowerShell 执行 `usbipd detach --busid i-j`，其中 i-j 换成实际总线号。关闭串口和调试会话后再切换归属。

同时连接多块 C6 时，先断开 WSL 中上一块板，再用 --busid 指定目标（i-j 为示例）。烧录 Apollo 时只保留一个可见的 ST-Link，烧录飞控时只保留一个可见的 Crazyradio。各脚本的 --help 与文件头说明同步。
