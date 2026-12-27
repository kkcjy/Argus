"""Argus 电脑端工具。在仓库根目录执行以下命令。

    python3 -B host/meshvision.py                 # 默认预览并临时采集全部无线视频源
    python3 -B host/meshvision.py capture 20      # 单板 USB 直连采集 20 秒

预览不限时。点击“保存并关闭”导出 MP4 并保留整段采集，普通关闭丢弃临时数据。
每个有完整帧的启动会话导出一个 MP4。暂停和 --mac 只影响显示。直连 capture 省略时长时默认 20 秒。

录像与设备选择
    * 串口：自动找到网关；capture 会自动找非网关的串口。
      如果检测到多个串口分不清，再加 --port 手动指定。
    * 视频源：预览默认看第一个视频源；想换源时用 --mac 指定。
    * 保存路径：自动建到 host/data/年-月-日-时-分/，不用手动输入。

预览快捷键：
    空格 暂停/继续，S 截图，F11 全屏，+ / - 缩放，0 适应窗口，
    1 原始大小，Ctrl+S 保存本次采集并关闭，Q 放弃采集并关闭（全屏时 Esc 先退出全屏）。
"""
import argparse
from collections import Counter
import csv
from datetime import datetime
import errno
import glob
import json
import math
import os
from pathlib import Path
import queue
import re
import select
import shutil
import tempfile
import struct
import subprocess
import sys
import termios
import threading
import time
import tty
import zlib

DATA = Path(__file__).resolve().parent / "data"


# --------------------------------------------------------------------------
# 保存目录：host/data/年-月-日-时-分/子目录
# --------------------------------------------------------------------------

def minute():
    path = DATA / datetime.now().strftime("%Y-%m-%d-%H-%M")
    DATA.mkdir(mode=0o700, exist_ok=True)
    path.mkdir(mode=0o700, exist_ok=True)
    return path


def output_name(name):
    if not name or Path(name).name != name or name in (".", ".."):
        raise ValueError("--out 仅接受子目录名，例如 flight01")
    return name


def output(name):
    output_name(name)
    folder = minute()
    index = 1
    path = folder / name
    while path.exists():
        index += 1
        path = folder / f"{name}-{index:02d}"
    print(path, flush=True)
    return path


def snapshot():
    return minute() / datetime.now().strftime("frame-%S-%f.png")


# --------------------------------------------------------------------------
# USB 串口收发：每包用 RMU1 包起来，带长度和 CRC 校验
# --------------------------------------------------------------------------

def envelope(data):
    return (
        struct.pack("<4sH", b"RMU1", len(data))
        + data
        + struct.pack("<I", zlib.crc32(data))
    )


class Decoder:
    def __init__(self):
        self.buf = bytearray()
        self.errors = 0

    def feed(self, data):
        self.buf.extend(data)
        b = self.buf
        while len(b) >= 6:
            pos = b.find(b"RMU1")
            if pos < 0:
                del b[:-3]
                break
            del b[:pos]
            if len(b) < 6:
                break
            n = int.from_bytes(b[4:6], "little")
            if 0 < n <= 1200:
                if len(b) < 10 + n:
                    break
                packet = bytes(b[6 : n + 6])
                if zlib.crc32(packet) == int.from_bytes(b[n + 6 : n + 10], "little"):
                    del b[: n + 10]
                    yield packet
                    continue
            self.errors += 1
            del b[0]


class Port:
    def __init__(self, path):
        self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            self.initial = termios.tcgetattr(self.fd)
            tty.setraw(self.fd)
        except BaseException:
            os.close(self.fd)
            raise
        self.decoder = Decoder()

    def send(self, data):
        buf = envelope(data)
        while buf:
            if not select.select([], [self.fd], [], 2)[1]:
                raise TimeoutError("USB write stalled")
            buf = buf[os.write(self.fd, buf) :]

    def read(self, timeout=0.1):
        if not select.select([self.fd], [], [], timeout)[0]:
            return b""
        raw = os.read(self.fd, 65536)
        if not raw:
            raise ConnectionError("USB disconnected")
        return raw

    def boot_debug(self):
        """仅直连 debug 固件需要 BOOT 0，网关和视频节点上电自启。"""
        self.send(b"BOOT\0")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        try:
            termios.tcsetattr(self.fd, termios.TCSANOW, self.initial)
        finally:
            os.close(self.fd)


# --------------------------------------------------------------------------
# 自动找串口：先找稳定的 by-id 路径，再退回 ttyACM / ttyUSB
# --------------------------------------------------------------------------

SERIAL_PATTERNS = (
    "/dev/serial/by-id/usb-Espressif*",
    "/dev/ttyACM*",
    "/dev/ttyUSB*",
)


def serial_candidates():
    """列出常见 USB 串口，优先使用不会随插拔变化的 by-id 路径。"""
    found = []
    seen = set()
    for pattern in SERIAL_PATTERNS:
        for path in sorted(glob.glob(pattern)):
            real = os.path.realpath(path)
            if real not in seen:
                seen.add(real)
                found.append(path)
    return found


def probe_gateway(path, timeout=2.5):
    """短暂读取串口，看它会不会发出 gateway 网关的 STAT 状态。"""
    end = time.monotonic() + timeout
    try:
        with Port(path) as port:
            while time.monotonic() < end:
                for p in port.decoder.feed(port.read(0.2)):
                    if not p.startswith(b"STAT "):
                        continue
                    fields = p.decode(errors="replace").split()
                    if len(fields) == 8 and fields[2] == "gateway":
                        return True
    except (OSError, termios.error):
        return False
    return False


def detect_gateway():
    candidates = serial_candidates()
    if not candidates:
        raise SystemExit("未找到 USB 串口设备；请检查网关 USB 连接，或用 --port 指定")
    for path in candidates:
        if probe_gateway(path):
            print(f"已识别网关串口: {path}", file=sys.stderr)
            return path
    if len(candidates) == 1:
        print(f"使用串口: {candidates[0]}", file=sys.stderr)
        return candidates[0]
    raise SystemExit("检测到多个串口但无法确认网关，请用 --port 指定：\n"
                     + "\n".join(f"  {p}" for p in candidates))


def detect_capture_port():
    candidates = serial_candidates()
    if not candidates:
        raise SystemExit("未找到 USB 串口设备；请检查连接，或用 --port 指定")
    if len(candidates) == 1:
        print(f"使用串口: {candidates[0]}", file=sys.stderr)
        return candidates[0]
    others = [p for p in candidates if not probe_gateway(p)]
    if len(others) == 1:
        print(f"已识别采集串口: {others[0]}", file=sys.stderr)
        return others[0]
    raise SystemExit("检测到多个串口，请用 --port 指定：\n"
                     + "\n".join(f"  {p}" for p in candidates))


# --------------------------------------------------------------------------
# 网关转发的 Mesh RTP 包：拆出视频并校验完整性
# --------------------------------------------------------------------------

RTP_HEADER = struct.Struct("!BBHII")


def unpack(packets):
    out = bytearray()
    active = None
    expected = None
    end = False
    for raw in packets:
        v, pt, seq, ts, ssrc = RTP_HEADER.unpack_from(raw)
        if (
            end
            or v != 128
            or pt & 127 != 96
            or len(raw) <= 12
            or expected
            and expected != (ts, ssrc, seq)
        ):
            raise ValueError("RTP discontinuity")
        expected = (ts, ssrc, (seq + 1) & 65535)
        end = bool(pt & 128)
        p = raw[12:]
        typ = p[0] & 31
        if typ == 28 and len(p) > 2:
            header = (p[0] & 224) | (p[1] & 31)
            if p[1] & 128:
                if active is not None or p[1] & 64:
                    raise ValueError("Invalid FU-A start")
                active = header
                out.extend(b"\0\0\0\1" + bytes([header]))
            if active != header:
                raise ValueError("Missing FU-A start")
            out.extend(p[2:])
            if p[1] & 64:
                active = None
        elif typ == 24 and active is None:
            rest = p[1:]
            while rest:
                n = int.from_bytes(rest[:2], "big")
                if n < 1 or n + 2 > len(rest) or not 1 <= rest[2] & 31 <= 23:
                    raise ValueError("bad STAP-A")
                out.extend(b"\0\0\0\1" + rest[2 : 2 + n])
                rest = rest[2 + n :]
        elif 1 <= typ <= 23 and active is None:
            out.extend(b"\0\0\0\1" + p)
        else:
            raise ValueError("Unexpected payload")
    if not end or active is not None:
        raise ValueError("Incomplete access unit")
    return bytes(out)


def mesh_packet(raw):
    """解析 Argus 沿用的 RM 扩展，按 AP MAC 和启动会话区分视频源，再还原 RTP 包。"""
    if not 28 < len(raw) <= 1200 or raw[12:16] != b"RM\0\3":
        raise ValueError("invalid RM extension")
    v, pt, seq, ts, ssrc = RTP_HEADER.unpack_from(raw)
    mac, session, index = struct.unpack_from("!6sIH", raw, 16)
    side = ssrc & 255
    if v != 0x90 or pt & 127 != 96 or side > 1 or raw[8:11] != mac[3:]:
        raise ValueError("invalid mesh RTP header")
    key = f"{mac.hex()}-{session:08x}"
    return key, ts, side, index, b"\x80" + raw[1:12] + raw[28:]


def ordered(group):
    if not group or max(group) + 1 != len(group):
        raise ValueError("missing packet")
    data = unpack(group[i] for i in range(len(group)))
    types = {n[0] & 31 for n in re.split(b"\0\0\0\1", data) if n}
    if not {7, 8, 5}.issubset(types):
        raise ValueError("need SPS PPS IDR")
    return data


def complete(group):
    return (bool(group) and max(group) == len(group)-1
            and bool(group[len(group)-1][1] & 128))


# --------------------------------------------------------------------------
# Apollo AV4 直连采集：单板通过 USB 发送 raw 数据，或旧固件的 Y5 控制台
# --------------------------------------------------------------------------

AV4_N = 14918
AV4_HEADER = struct.Struct("<BBIII")
AV4_FOOT = struct.Struct("<HBB4s")


def av4_sizes(payloads):
    halves = {b"AV4T": {}, b"AV4B": {}}
    counts = {}
    for data in payloads:
        if len(data) != 14900:
            raise ValueError("expected 14900-byte payload")
        n, i, count, tag = struct.unpack_from("<HBB4s", data, 14892)
        if (tag not in halves or not 0 <= i < count <= 7 or not 0 < n <= 14892
                or (i < count - 1 and n != 14892) or any(data[n:14892])
                or i in halves[tag] or counts.setdefault(tag, count) != count):
            raise ValueError("invalid or duplicate fragment")
        halves[tag][i] = n
    if any(len(parts) != counts.get(tag) for tag, parts in halves.items()):
        raise ValueError("incomplete frame")
    return tuple(sum(parts.values()) for parts in halves.values())


def av4_packets(chunks, mode, counts):
    buf = bytearray()
    partial = bytearray()
    for chunk in chunks:
        buf.extend(chunk)
        if mode == "y5":
            while b"\n" in buf:
                i = buf.index(10)
                line = bytes(buf[:i])
                del buf[: i + 1]
                if not line.startswith(b"\0Y5") or len(line) < 4:
                    continue
                idx = line[3] - 64
                if idx == 0 and partial:
                    counts["broken_record"] += 1
                    partial.clear()
                piece = line[4:].replace(b"\x1b*", b"\n").replace(b"\x1b;", b"\x1b")
                if idx * 512 != len(partial) or len(piece) != min(
                    512, AV4_N - len(partial)
                ):
                    partial.clear()
                    counts["bad_record"] += 1
                    continue
                partial.extend(piece)
                if len(partial) == AV4_N:
                    yield bytes(partial)
                    partial.clear()
            if len(buf) > 8192:
                buf.clear()
                counts["overflow"] += 1
        else:
            while len(buf) >= AV4_N:
                pos = buf.find(b"\x01\x04")
                if pos < 0:
                    del buf[:-1]
                    break
                del buf[:pos]
                if len(buf) < AV4_N:
                    break
                if AV4_HEADER.unpack_from(buf)[-1] != 14900:
                    del buf[0]
                    continue
                raw = bytes(buf[:AV4_N])
                good = zlib.crc32(raw[:-4]) == int.from_bytes(raw[-4:], "little")
                del buf[: AV4_N if good else 1]
                yield raw
    counts["tail_bytes"] = len(buf) + len(partial)


def archive(chunks, mode, dest, source):
    dest.mkdir(parents=True, exist_ok=False)
    counts = Counter()
    active = None
    parts = {}
    total = {}
    previous = None
    with (dest / "frames.csv").open("x", newline="") as f, (dest / "input.bin").open(
        "xb"
    ) as raw:
        writer = csv.writer(f)
        writer.writerow("sequence camera_ms host_ns top bottom".split())

        def logged():
            for data in chunks:
                raw.write(data)
                yield data

        for packet in av4_packets(logged(), mode, counts):
            if zlib.crc32(packet[:-4]) != int.from_bytes(packet[-4:], "little"):
                counts["crc"] += 1
                continue
            magic, fmt, seq, ms, length = AV4_HEADER.unpack_from(packet)
            if (magic, fmt, length) != (1, 4, 14900):
                counts["other_format"] += 1
                continue
            payload = packet[14:-4]
            n, idx, count, tag = AV4_FOOT.unpack_from(payload, 14892)
            if tag not in (b"AV4T", b"AV4B") or not 0 <= idx < count <= 7:
                counts["bad_fragment"] += 1
                continue
            key = seq, ms
            if active != key:
                if parts:
                    counts["incomplete"] += 1
                active, parts, total = key, {}, {}
            if key == previous:
                counts["duplicate"] += 1
                continue
            if total.setdefault(tag, count) != count or (tag, idx) in parts:
                counts["duplicate_or_conflict"] += 1
                continue
            parts[tag, idx] = payload
            if len(total) < 2 or len(parts) != sum(total.values()):
                continue
            try:
                lengths = av4_sizes(parts.values())
            except ValueError:
                counts["bad_frame"] += 1
                parts.clear()
                continue
            now = time.monotonic_ns()
            for tag, label in ((b"AV4T", "top"), (b"AV4B", "bottom")):
                with (dest / f"{counts['frames']:06d}-{label}.h264").open("xb") as h:
                    for i in range(total[tag]):
                        p = parts[tag, i]
                        h.write(p[: int.from_bytes(p[14892:14894], "little")])
            writer.writerow([seq, ms, now, *lengths])
            f.flush()
            if previous:
                gap = (seq - previous[0]) % (1 << 32)
                if 1 < gap < 2**31:
                    counts["missing_seq"] += gap - 1
            previous = key
            parts.clear()
            counts["frames"] += 1
    if parts:
        counts["incomplete"] += 1
    result = dict(source=source, mode=mode, **counts)
    (dest / "capture.json").write_text(json.dumps(result, indent=2))
    if not counts["frames"]:
        raise ValueError(f"No complete AV4 frames: {result}")
    return result


# --------------------------------------------------------------------------
# 通过网关接收并保存视频（可同时接收多路视频源）
# --------------------------------------------------------------------------

class Stream:
    """管理单个设备的一次启动会话。仅将时间戳相同且完整的上下半幅写入录像。"""

    def __init__(self, path):
        path.mkdir()
        self.path = path
        self.counts = Counter(complete=0, incomplete=0)
        self.frames = {}
        self.pending_incomplete = 0
        self.expected = [None, None]
        self.recent = {}
        with (path / "delivery.csv").open("x") as f:
            csv.writer(f).writerow(["timestamp", "first_rx_ns", "last_rx_ns", "packets", "result"])

    def add(self, ns, ts, side, index, packet):
        if ts in self.recent:
            self.counts["late"] += 1
            return
        frame = self.frames.setdefault(ts, [ns, ns, ({}, {}), False])
        frame[1] = ns
        group = frame[2][side]
        if index in group:
            self.counts["duplicates"] += 1
            if group[index] != packet:
                frame[3] = True
        else:
            group[index] = packet
            self.counts["packets"] += 1

    def flush(self, now=None):
        # 先暂存一下，等网络乱序的包到齐；链路卡住时也限制缓存数量。
        for ts, (first, last, pair, conflict) in list(self.frames.items()):
            if now is not None and now - first < 500_000_000 and len(self.frames) <= 32:
                break
            del self.frames[ts]
            self.recent[ts] = True
            if len(self.recent) > 128:
                del self.recent[next(iter(self.recent))]
            # 上下半幅各自统计能看出来的 RTP 序号缺口。
            for side, group in enumerate(pair):
                for index in sorted(group):
                    seq = int.from_bytes(group[index][2:4], "big")
                    expected = self.expected[side]
                    if expected is not None:
                        gap = (seq - expected) & 65535
                        if gap >= 32768:
                            continue
                        self.counts["sequence_gaps"] += gap
                    self.expected[side] = (seq + 1) & 65535
            try:
                if conflict:
                    raise ValueError("conflicting duplicate")
                upper, lower = map(ordered, pair)
            except ValueError as exc:
                result = str(exc)
                self.counts["incomplete"] += 1
                self.pending_incomplete += 1
            else:
                for name, data in (("top", upper), ("bottom", lower)):
                    with (self.path / (name + ".h264")).open("ab") as f:
                        f.write(data)
                position = "interior" if self.counts["complete"] else "leading"
                self.counts[position + "_incomplete"] += self.pending_incomplete
                self.pending_incomplete = 0
                self.counts["complete"] += 1
                result = "complete"
            with (self.path / "delivery.csv").open("a") as f:
                csv.writer(f).writerow([ts, first, last, sum(map(len, pair)), result])


def gateway(port, deadline, counts, stop=None):
    def active():
        return time.monotonic() < deadline and (stop is None or not stop.is_set())

    while active():
        try:
            with Port(port) as dev:
                try:
                    while active():
                        chunk = dev.read()
                        ns = time.monotonic_ns()
                        yield ns, dev.decoder.feed(chunk)
                finally:
                    counts["usb_errors"] += dev.decoder.errors
        except (OSError, termios.error) as exc:
            if not isinstance(exc, (ConnectionError, termios.error)) and exc.errno not in (
                errno.ENOENT, errno.EIO, errno.ENODEV, errno.ENXIO
            ):
                raise
            print(f"Gateway unavailable {exc}", flush=True)
            counts["usb_retries"] += 1
            time.sleep(0.5)


def receive(port, dest, seconds, *, stop=None, preview=None):
    """同一批网关数据用于全源存档和单路预览，停止后结算重排窗口中的帧。"""
    dest.mkdir(parents=True)
    streams = {}
    counts = Counter()
    start = time.monotonic()
    deadline = start + seconds
    with (dest / "nodes.csv").open("x") as log, (dest / "incoming.rtp").open("xb") as raw:
        writer = csv.writer(log)
        writer.writerow("host_ns mac mode level parent rssi passed drops".split())
        for ns, packets in gateway(port, deadline, counts, stop):
            if preview is not None:
                packets = list(packets)
            for p in packets:
                if p.startswith(b"STAT "):
                    if re.fullmatch(rb"STAT [0-9a-f]{12} (gateway|relay|camera) [0-9]+ [0-9a-f]{12} -?[0-9]+ [0-9]+ [0-9]+", p):
                        writer.writerow([ns, *p.decode().split()[1:]])
                        log.flush()
                        if preview is None:
                            print(p.decode(), flush=True)
                    else:
                        counts["invalid_status"] += 1
                    continue
                try:
                    key, ts, side, idx, packet = mesh_packet(p)
                except ValueError:
                    counts["invalid_rtp"] += 1
                    continue
                raw.write(struct.pack("!QH", ns, len(p)) + p)
                if key not in streams:
                    streams[key] = Stream(dest / key)
                streams[key].add(ns, ts, side, idx, packet)
            for stream in streams.values():
                stream.flush(ns)
            if preview is not None:
                preview(packets)
    for stream in streams.values():
        stream.flush()
        position = "trailing" if stream.counts["complete"] else "leading"
        stream.counts[position + "_incomplete"] += stream.pending_incomplete
    result = dict(counts, seconds=time.monotonic() - start,
                  streams={k: v.counts for k, v in streams.items()},
                  complete=sum(v.counts["complete"] for v in streams.values()))
    (dest / "summary.json").write_text(json.dumps(result, indent=2))
    return result


# --------------------------------------------------------------------------
# 无线录像导出与实时预览
# --------------------------------------------------------------------------

def recording_rate(folder):
    """用 90 kHz RTP 时间戳计算平均帧率，供固定帧率 MP4 播放。"""
    with (folder / "delivery.csv").open(newline="") as f:
        frames = [(int(r["timestamp"]), int(r["first_rx_ns"]))
                  for r in csv.DictReader(f) if r["result"] == "complete"]
    if len(frames) < 2:
        return 15
    elapsed = sum((b[0] - a[0]) & 0xffffffff for a, b in zip(frames, frames[1:])) / 90000
    received = (frames[-1][1] - frames[0][1]) / 1e9
    # 乱序或时间戳跳变可能产生接近一次整圈的间隔。
    if elapsed <= 0 or elapsed > received + 60:
        elapsed = received
    return min(30, (len(frames) - 1) / elapsed) if elapsed > 0 else 15


def export_videos(dest):
    """逐会话导出已归档的完整帧，保留原始数据以便导出失败后重试。"""
    streams = json.loads((dest / "summary.json").read_text())["streams"]
    sources = [key for key, counts in streams.items() if counts["complete"]]
    if not sources:
        print("没有完整视频帧，已保留采集记录。", file=sys.stderr)
        return False
    success = True
    for key in sources:
        folder = dest / key
        target = dest / ("video.mp4" if len(sources) == 1 else f"{key}.mp4")
        print(f"正在导出 {target}", flush=True)
        try:
            rate = recording_rate(folder)
            # Stream.flush 只写同一时间戳下的完整帧对，两路可按写入顺序拼接。
            with tempfile.TemporaryDirectory(dir=dest) as tmp:
                movie = Path(tmp) / "video.mp4"
                subprocess.run([
                    "ffmpeg", "-nostdin", "-loglevel", "error", "-xerror",
                    "-r", str(rate), "-i", str(folder / "top.h264"),
                    "-r", str(rate), "-i", str(folder / "bottom.h264"),
                    "-filter_complex", "vstack=inputs=2:shortest=1", "-c:v", "libx264",
                    "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                    "-movflags", "+faststart", str(movie)], check=True)
                movie.rename(target)
        except (OSError, subprocess.CalledProcessError, ValueError) as exc:
            print(f"MP4 导出失败，原始数据保留在 {folder}（{exc}）", file=sys.stderr)
            success = False
    return success


def run_preview(argv):
    parser = argparse.ArgumentParser(
        prog="meshvision.py preview",
        description="Argus 实时预览一路视频。Ctrl+S 保存所有源并按会话导出 MP4，Q 丢弃本次录像。")
    parser.add_argument("--port", help="网关串口；省略时自动识别")
    parser.add_argument("--out", type=output_name, default="preview", help="保存子目录名，默认 preview")
    parser.add_argument("--mac", help="视频源 MAC（带不带冒号都行）；省略时用第一个视频源")
    args = parser.parse_args(argv)
    port = args.port or detect_gateway()
    mac = args.mac.replace(":", "").replace("-", "").lower() if args.mac else None
    if mac is not None and not re.fullmatch(r"[0-9a-f]{12}", mac):
        parser.error("--mac 需要 12 位十六进制 MAC，例如 90da7215faad")

    try:
        from PyQt5.QtCore import Qt, QRectF, QTimer
        from PyQt5.QtGui import (QColor, QIcon, QImage, QKeySequence, QLinearGradient,
                                 QPainter, QPen, QPixmap)
        from PyQt5.QtWidgets import (QApplication, QFrame, QMainWindow, QLabel, QWidget,
                                     QVBoxLayout, QHBoxLayout, QPushButton, QScrollArea,
                                     QShortcut)
    except ImportError as exc:
        raise SystemExit(f"实时预览需要 PyQt5：{exc}")

    frames = queue.Queue(maxsize=2)
    status = {}
    errors = []

    stop = threading.Event()
    pending = {}
    source = mac

    def preview(packets):
        nonlocal source
        for raw in packets:
            if raw.startswith(b"STAT "):
                fields = raw.decode(errors="replace").split()
                if len(fields) == 8 and fields[3].isdigit() and fields[2] in ("relay", "camera"):
                    status[fields[1]] = (int(fields[3]), fields[5], fields[4])
                continue
            try:
                key, ts, side, index, packet = mesh_packet(raw)
            except ValueError:
                continue
            source = source or key[:12]
            if key[:12] != source:
                continue
            pair = pending.setdefault((key, ts), ({}, {}))
            pair[side][index] = packet
            if len(pending) > 12:
                del pending[next(iter(pending))]
            if not all(complete(group) for group in pair):
                continue
            del pending[key, ts]
            try:
                top, bottom = map(ordered, pair)
            except ValueError:
                continue
            if stop.is_set():
                return
            try:
                decoder.stdin.write(top + bottom)
                decoder.stdin.flush()
            except BrokenPipeError:
                return
            status["source"] = source

    def record():
        try:
            receive(port, staging, float("inf"), stop=stop, preview=preview)
        except Exception as exc:
            errors.append(exc)
            print(f"预览采集中断：{exc}", file=sys.stderr)

    def decode(pipe):
        while True:
            data = pipe.read(804*704)
            if len(data) != 804*704:
                errors.append(RuntimeError("decoder stopped"))
                return
            if frames.full():
                try:
                    frames.get_nowait()
                except queue.Empty:
                    pass
            frames.put(QImage(data, 804, 704, 804, QImage.Format_Grayscale8).copy())

    empty_state = (
        '<div align="center">'
        '<p style="margin:0;font-size:16px;color:#d6dacc;">等待网关视频…</p>'
        '<p style="margin:6px 0 0 0;font-size:12px;color:#7f8576;">正在连接网关串口</p>'
        '</div>'
    )

    def draw_mark(painter, rect):
        painter.setRenderHint(QPainter.Antialiasing)
        radius = rect.width() * 0.3
        gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
        gradient.setColorAt(0, QColor("#7e8d64"))
        gradient.setColorAt(1, QColor("#55613f"))
        painter.setPen(Qt.NoPen)
        painter.setBrush(gradient)
        painter.drawRoundedRect(rect, radius, radius)
        cx = rect.left() + rect.width() * 0.34
        cy = rect.top() + rect.height() * 0.66
        dot = rect.width() * 0.07
        painter.setBrush(QColor("#f5f7f0"))
        painter.drawEllipse(QRectF(cx - dot, cy - dot, dot * 2, dot * 2))
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(QColor("#f5f7f0"), rect.width() * 0.085, Qt.SolidLine, Qt.RoundCap))
        for factor in (0.24, 0.40):
            r = rect.width() * factor
            painter.drawArc(QRectF(cx - r, cy - r, r * 2, r * 2), 0, 90 * 16)

    class Mark(QWidget):
        def __init__(self):
            super().__init__()
            self.setFixedSize(28, 28)

        def paintEvent(self, event):
            painter = QPainter(self)
            draw_mark(painter, QRectF(self.rect()))

    class Viewer(QMainWindow):
        PAD = 14

        def __init__(self):
            super().__init__()
            self.setWindowTitle("Argus · 实时图传")
            self.setMinimumSize(640, 420)
            self.resize(844, min(844, QApplication.primaryScreen().availableGeometry().height()-70))
            icon = QPixmap(64, 64)
            icon.fill(Qt.transparent)
            painter = QPainter(icon)
            draw_mark(painter, QRectF(4, 4, 56, 56))
            painter.end()
            self.setWindowIcon(QIcon(icon))
            self.setStyleSheet("""
                QWidget {color:#3e4237; font:14px "Noto Sans CJK SC";}
                QMainWindow, QWidget#root {background:#f4f5ef;}
                QFrame#header {background:#fbfcf8; border:none;
                               border-bottom:1px solid #e4e7dc;}
                QLabel#brand {font:bold 17px "DejaVu Sans"; color:#2c3027;}
                QLabel#camera {background:#f3f5ee; color:#5d6351;
                               border:1px solid #dfe3d6; border-radius:9px;
                               padding:4px 10px; font-size:12px;}
                QLabel#info {color:#666c59; font-size:13px;}
                QLabel#info[error="true"] {color:#ad4b34; font-weight:600;}
                QLabel#link {border-radius:12px; padding:4px 12px; font-size:12px;
                             font-weight:600; border:1px solid #d9dcd1;
                             background:#e9ebe3; color:#6e7365;}
                QLabel#link[state="streaming"] {background:#e2efd4; color:#48652f;
                                           border-color:#cde1b9;}
                QLabel#link[state="paused"] {background:#f7edd8; color:#8a6225;
                                             border-color:#ebd9b5;}
                QLabel#link[state="idle"] {background:#e9ebe3; color:#6e7365;
                                           border-color:#d9dcd1;}
                QPushButton {background:transparent; border:none; border-radius:9px;
                             min-height:34px; color:#4b5043; padding:0 12px;
                             font-size:13px;}
                QPushButton:hover {background:#e7eadf; color:#33382b;}
                QPushButton:pressed {background:#dce1d0;}
                QFrame#group {background:#eef0e8; border:1px solid #e0e3d8;
                              border-radius:11px;}
                QFrame#group QPushButton {min-height:30px; padding:0 10px;
                                          border-radius:8px;}
                QFrame#group QPushButton#zoom {font:17px "DejaVu Sans"; padding:0 9px;
                                               min-width:30px;}
                QPushButton#zoom {font:17px "DejaVu Sans"; padding:0 9px; min-width:30px;}
                QPushButton#save {background:#667150; color:#f8f9f4; padding:0 16px;
                                  font-weight:600;}
                QPushButton#save:hover {background:#566043; color:#ffffff;}
                QPushButton#save:pressed {background:#4b543a;}
                QToolTip {background:#343a2c; color:#f4f6ee; padding:5px 7px;
                          border:none;}
                QScrollArea#stage {background:#181a16; border:1px solid #2b2e26;
                                   border-radius:14px;}
                QScrollArea#stage::corner {background:transparent; border:none;}
                QWidget#stageViewport {background:#181a16; border-radius:13px;}
                QLabel#image {background:transparent; border:none; color:#9ea495;
                              font-size:15px;}
                QLabel#toast {background:rgba(24,27,22,238); color:#f1f3ea;
                              border:1px solid rgba(255,255,255,30); border-radius:11px;
                              padding:8px 16px; font-size:13px;}
                QLabel#toast[error="true"] {background:rgba(126,49,33,246);
                                            border-color:rgba(255,255,255,40);}
                QScrollBar:vertical {background:transparent; width:10px;
                                     margin:6px 2px;}
                QScrollBar::handle:vertical {background:#4c5343; border-radius:4px;
                                             min-height:32px;}
                QScrollBar::handle:vertical:hover {background:#616a54;}
                QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {height:0;}
                QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
                    background:transparent;}
                QScrollBar:horizontal {background:transparent; height:10px;
                                       margin:2px 6px;}
                QScrollBar::handle:horizontal {background:#4c5343; border-radius:4px;
                                               min-width:32px;}
                QScrollBar::handle:horizontal:hover {background:#616a54;}
                QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {width:0;}
                QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {
                    background:transparent;}
            """)
            body = QWidget()
            body.setObjectName("root")
            self.setCentralWidget(body)
            layout = QVBoxLayout(body)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(0)
            header_bar = QFrame()
            header_bar.setObjectName("header")
            header = QHBoxLayout(header_bar)
            header.setContentsMargins(18, 12, 18, 12)
            header.setSpacing(12)
            layout.addWidget(header_bar)
            header.addWidget(Mark())
            brand = QLabel("Argus")
            brand.setObjectName("brand")
            header.addWidget(brand)
            self.camera = QLabel("VD55G1   ·   804 × 704")
            self.camera.setObjectName("camera")
            self.camera.setVisible(self.width() >= 700)
            header.addWidget(self.camera)
            header.addStretch()
            self.info = QLabel()
            self.info.setObjectName("info")
            header.addWidget(self.info)
            self.link = QLabel("正在连接")
            self.link.setObjectName("link")
            self.link.setProperty("state", "idle")
            header.addWidget(self.link)
            stage = QVBoxLayout()
            stage.setContentsMargins(16, 14, 16, 10)
            layout.addLayout(stage, 1)
            self.area = QScrollArea()
            self.area.setObjectName("stage")
            self.area.setFrameShape(QFrame.NoFrame)
            self.area.setAlignment(Qt.AlignCenter)
            self.area.setWidgetResizable(False)
            viewport = self.area.viewport()
            viewport.setObjectName("stageViewport")
            viewport.setAttribute(Qt.WA_StyledBackground, True)
            self.image = QLabel(empty_state)
            self.image.setObjectName("image")
            self.image.setAlignment(Qt.AlignCenter)
            self.image.setContentsMargins(self.PAD, self.PAD, self.PAD, self.PAD)
            self.area.setWidget(self.image)
            stage.addWidget(self.area)
            controls_bar = QWidget()
            controls = QHBoxLayout(controls_bar)
            controls.setContentsMargins(16, 8, 16, 14)
            controls.setSpacing(8)
            layout.addWidget(controls_bar)

            def button(parent, text, tip, action, name=None):
                btn = QPushButton(text)
                btn.setToolTip(tip)
                btn.setCursor(Qt.PointingHandCursor)
                btn.setFocusPolicy(Qt.NoFocus)
                if name:
                    btn.setObjectName(name)
                btn.clicked.connect(action)
                parent.addWidget(btn)
                return btn

            self.pause = button(controls, "暂停", "暂停显示，后台继续接收（空格）", self.toggle)
            controls.addStretch()
            group = QFrame()
            group.setObjectName("group")
            group_layout = QHBoxLayout(group)
            group_layout.setContentsMargins(2, 2, 2, 2)
            group_layout.setSpacing(2)
            controls.addWidget(group)
            controls.addStretch()
            button(group_layout, "−", "缩小画面（−）", lambda: self.zoom(0.8), "zoom")
            self.fit = button(group_layout, "适应窗口", "完整显示画面并重置缩放（0）", self.reset)
            button(group_layout, "+", "放大画面，滚动查看局部（+）", lambda: self.zoom(1.25), "zoom")
            button(group_layout, "1:1", "按原始像素显示（1）", self.original)
            self.full = button(controls, "全屏", "切换全屏显示（F11）", self.fullscreen)
            button(controls, "截图", "保存当前原始分辨率画面到 host/data（S）", self.save)
            self.keep = False
            button(controls, "保存并关闭", "导出所有视频源的 MP4 并保存原始数据（Ctrl+S）",
                   self.save_session, "save")
            self.paused = False
            self.scale = None
            self.frame = self.latest = None
            self.start = time.monotonic()
            self.last = self.count = self.fps = 0
            self.toast = QLabel(viewport)
            self.toast.setObjectName("toast")
            self.toast.setAlignment(Qt.AlignCenter)
            self.toast.setAttribute(Qt.WA_TransparentForMouseEvents)
            self.toast.hide()
            self.toast_until = 0
            for key, action in [("Ctrl+S",self.save_session), ("Space",self.toggle), ("S",self.save), ("F11",self.fullscreen),
                                ("0",self.reset), ("1",self.original), ("Q",self.close),
                                ("+",lambda: self.zoom(1.25)), ("-",lambda: self.zoom(.8)),
                                ("Esc",lambda: self.fullscreen() if self.isFullScreen() else self.close())]:
                QShortcut(QKeySequence(key), self, activated=action)
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.update_video)
            self.timer.start(25)

        def save_session(self):
            self.keep = True
            self.close()

        def toggle(self):
            self.paused = not self.paused
            self.pause.setText("继续" if self.paused else "暂停")
            self.pause.setToolTip("回到最新画面（空格）" if self.paused else "暂停显示，后台继续接收（空格）")
            if not self.paused:
                self.frame = self.latest
                self.draw()

        def fullscreen(self):
            if self.isFullScreen():
                self.showNormal()
            else:
                self.showFullScreen()
            self.full.setText("退出全屏" if self.isFullScreen() else "全屏")

        def reset(self):
            self.scale = None
            self.draw()

        def original(self):
            self.scale = 1
            self.draw()

        def zoom(self, factor):
            pix = self.image.pixmap()
            base = self.scale if self.scale is not None else (
                pix.width()/804 if pix is not None and not pix.isNull() else 1)
            self.scale = max(.25, min(4, base * factor))
            self.draw()

        def resizeEvent(self, event):
            super().resizeEvent(event)
            if hasattr(self, "camera"):
                self.camera.setVisible(self.width() >= 700)
            if hasattr(self, "frame"):
                QTimer.singleShot(0, self.draw)
            if hasattr(self, "toast"):
                QTimer.singleShot(0, self.place_toast)

        def draw(self):
            if self.frame is None:
                return
            size = self.area.viewport().size()
            avail_w = max(1, size.width() - 2*self.PAD)
            avail_h = max(1, size.height() - 2*self.PAD)
            scale = self.scale or min(avail_w/804, avail_h/704)
            pix = QPixmap.fromImage(self.frame).scaledToWidth(
                max(1, int(804*scale)), Qt.SmoothTransformation)
            self.image.setPixmap(pix)
            self.image.resize(pix.width() + 2*self.PAD, pix.height() + 2*self.PAD)

        def place_toast(self):
            if not self.toast.isVisible():
                return
            self.toast.adjustSize()
            area = self.area.viewport().rect()
            self.toast.move(area.center().x() - self.toast.width()//2,
                            area.bottom() - self.toast.height() - 18)

        def show_toast(self, text, tip="", error=False):
            self.toast.setText(text)
            self.toast.setToolTip(tip)
            if self.toast.property("error") != error:
                self.toast.setProperty("error", error)
                self.toast.style().unpolish(self.toast)
                self.toast.style().polish(self.toast)
            self.toast_until = time.monotonic() + 2.8
            self.toast.show()
            self.place_toast()
            self.toast.raise_()

        def save(self):
            if self.frame is None:
                self.show_toast("尚未收到画面")
                return
            try:
                path = snapshot()
                if not self.frame.save(str(path)):
                    raise OSError("PNG 写入失败")
                self.show_toast(f"截图已保存   {path.name}", str(path))
            except OSError as exc:
                self.show_toast(f"保存失败   {exc}", error=True)

        def update_video(self):
            now = time.monotonic()
            try:
                self.latest = frames.get_nowait()
                self.last = now
                self.count += 1
                if not self.paused:
                    self.frame = self.latest
                    self.draw()
            except queue.Empty:
                pass
            if now-self.start >= 1.5:
                self.fps = self.count/(now-self.start)
                self.start, self.count = now, 0
            if self.toast.isVisible() and now >= self.toast_until:
                self.toast.hide()
            src = status.get("source", "")
            level, rssi, parent = status.get(src, (0, "—", "—"))
            route = {0:"等待拓扑", 2:"单跳直连"}.get(level, f"{level-1} 跳")
            if self.paused:
                state, label = "paused", "暂停"
            elif now - self.last < 1:
                state, label = "streaming", "实时"
            else:
                state, label = "idle", "等待视频"
            if self.link.property("state") != state:
                self.link.setProperty("state", state)
                self.link.style().unpolish(self.link)
                self.link.style().polish(self.link)
            self.link.setText(f"●  {label}")
            has_error = bool(errors)
            if self.info.property("error") != has_error:
                self.info.setProperty("error", has_error)
                self.info.style().unpolish(self.info)
                self.info.style().polish(self.info)
            self.info.setText("连接异常" if has_error else
                              f"{route}    ·    {rssi} dBm    ·    {self.fps:.1f} fps")
            self.info.setToolTip(str(errors[0]) if has_error else
                                 f"视频源   {src or '—'}\n父节点   {parent}\n网络层级   {level or '—'}")

    app = QApplication([])
    decoder = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-probesize", "32",
        "-analyzeduration", "0", "-threads", "1", "-f", "h264", "-i", "pipe:0",
        "-pix_fmt", "gray", "-vsync", "0", "-f", "rawvideo", "pipe:1"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    viewer = Viewer()
    try:
        DATA.mkdir(mode=0o700, exist_ok=True)
        # 临时目录与归档放在同一文件系统，保存时只需重命名。
        temp = Path(tempfile.mkdtemp(prefix=".preview-", dir=DATA))
        staging = temp / "preview"
        worker = threading.Thread(target=record)
        threading.Thread(target=decode, args=(decoder.stdout,), daemon=True).start()
        worker.start()
        viewer.show()
        code = app.exec_()
    finally:
        stop.set()
        decoder.terminate()
        try:
            decoder.wait(timeout=3)
        except subprocess.TimeoutExpired:
            decoder.kill()
            decoder.wait()
    worker.join()
    if viewer.keep:
        try:
            dest = output(args.out)
            staging.rename(dest)
        except OSError as exc:
            raise SystemExit(f"保存失败，临时目录保留在 {temp}（{exc}）")
        if not (dest / "summary.json").exists():
            print(f"采集未正常结束，仅保存了部分数据：{dest}", file=sys.stderr)
            code = 1
        elif not export_videos(dest):
            code = 1
    shutil.rmtree(temp)
    return code


# --------------------------------------------------------------------------
# 各子命令的入口
# --------------------------------------------------------------------------

def parse_seconds(text):
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("秒数格式不对：请填大于 0 的数字，例如 10 或 7.5")
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("秒数格式不对：请填大于 0 的数字，例如 10 或 7.5")
    return value


def run_capture(argv):
    parser = argparse.ArgumentParser(
        prog="meshvision.py capture",
        description="Argus 单板诊断，直连 C6 采集 AV4 或读取已有文件。默认采集 20 秒，不导出 MP4。")
    parser.add_argument("seconds", nargs="?", type=parse_seconds, default=20,
                        metavar="<秒数>", help="采集时长（秒），不写默认 20；读已有文件时不使用")
    src = parser.add_mutually_exclusive_group()
    src.add_argument("--port", help="C6 串口；省略时自动识别")
    src.add_argument("--file", type=Path, help="改为读取已有数据文件，不连接串口")
    parser.add_argument("--mode", choices=("raw", "y5"), default="raw",
                        help="raw=USB 二进制数据（默认）；y5=旧固件控制台文本")
    parser.add_argument("--out", default="capture", help="保存子目录名，默认 capture")
    args = parser.parse_args(argv)
    if args.file is None and args.port is None:
        args.port = detect_capture_port()
    dest = output(args.out)
    if args.file:
        with args.file.open("rb") as f:
            print(archive(iter(lambda: f.read(65536), b""), args.mode, dest, str(args.file)))
    else:
        with Port(args.port) as port:
            if args.mode == "raw":
                port.boot_debug()

            def serial_chunks():
                end = time.monotonic() + args.seconds
                while time.monotonic() < end:
                    yield port.read()

            print(archive(serial_chunks(), args.mode, dest, args.port))


COMMANDS = {"preview": run_preview, "capture": run_capture}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("-h", "--help"):
        parser = argparse.ArgumentParser(
            prog="meshvision.py",
            description="Argus 电脑端工具：省略子命令时默认启动实时预览。",
            epilog="预览一路并录制所有源。Ctrl+S 导出 MP4 并保留原始数据，Q 丢弃本次录像。\n"
                   "可选 --port 指定网关，--mac 选择显示源，--out 指定子目录。\n"
                   "capture  直连采集 Apollo AV4 数据，参数为秒数：capture <秒数>",
            formatter_class=argparse.RawDescriptionHelpFormatter)
        parser.add_argument("command", nargs="?", choices=COMMANDS, default="preview")
        parser.print_help()
        return 0
    if argv and argv[0] in COMMANDS:
        result = COMMANDS[argv[0]](argv[1:])
    else:
        result = run_preview(argv)
    return result if isinstance(result, int) else 0


if __name__ == "__main__":
    sys.exit(main())
