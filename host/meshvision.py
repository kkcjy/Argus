"""Argus 电脑端工具。在仓库根目录执行以下命令。

    python3 -B host/meshvision.py                 # 默认预览并临时采集全部无线视频源
    python3 -B host/meshvision.py capture 20      # 单板 USB 直连采集 20 秒

预览不限时。点击“保存并关闭”导出 MP4 并保留整段采集，普通关闭丢弃临时数据。
每个有完整帧的启动会话导出一个 MP4。暂停和 --mac 只影响显示。直连 capture 省略时长时默认 20 秒。

录像与设备选择
    * 串口：自动找到网关；capture 会自动找非网关的串口。
      如果检测到多个串口分不清，再加 --port 手动指定。
    * 视频源：预览默认看第一个视频源；想换源时用 --mac 指定。
    * 链路记录：nodes.csv 保存心跳，paths.csv 推断路径，summary.json 统计完整帧。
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


def reported_path(nodes, source, now):
    """从源 AP MAC 逐级查找父节点，返回推断路径和状态。

    now 与心跳时间均为主机单调时钟纳秒值。只有 ok 表示整条父链
    在三秒窗口内自洽。换父期间的异步心跳可能导致短暂的不一致。
    """
    chain = [source]
    expected = None
    while True:
        mac = chain[-1]
        if mac not in nodes:
            return chain, "unknown_parent"
        seen, mode, level, parent = nodes[mac]
        if now - seen > 3_000_000_000:
            return chain, "stale_parent"
        if parent in chain:
            return chain, "loop"
        if expected is not None and level != expected:
            return chain, "level_mismatch"
        if mode == "gateway":
            return chain, "ok" if level == 1 else "level_mismatch"
        if expected is not None and mode != "relay":
            return chain, "leaf_parent"
        if level < 2:
            return chain, "level_mismatch"
        chain.append(parent)
        expected = level - 1


def write_paths(dest):
    """按接收顺序回放心跳，每个非网关样本写一行，路径不完整时跳数留空。"""
    nodes = {}
    with (dest / "nodes.csv").open(newline="") as log, (dest / "paths.csv").open("x") as out:
        writer = csv.writer(out)
        writer.writerow(["host_ns", "source", "hops", "status", "path"])
        for row in csv.DictReader(log):
            ns, source = int(row["host_ns"]), row["mac"]
            nodes[source] = ns, row["mode"], int(row["level"]), row["parent"]
            if row["mode"] != "gateway":
                chain, status = reported_path(nodes, source, ns)
                writer.writerow([ns, source, len(chain) - 1 if status == "ok" else "",
                                 status, " -> ".join(chain)])


STATUS = re.compile(rb"STAT [0-9a-f]{12} (gateway|relay|camera) [0-9]+ [0-9a-f]{12} -?[0-9]+ [0-9]+ [0-9]+")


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
                    if STATUS.fullmatch(p):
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
    write_paths(dest)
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
        from PyQt5.QtGui import (QColor, QIcon, QImage, QKeySequence, QPainterPath,
                                 QPainter, QPen, QPixmap)
        from PyQt5.QtWidgets import (QApplication, QFrame, QMainWindow, QLabel, QWidget,
                                     QVBoxLayout, QHBoxLayout, QPushButton, QScrollArea,
                                     QShortcut, QComboBox)
    except ImportError as exc:
        raise SystemExit(f"实时预览需要 PyQt5：{exc}")

    frames = queue.Queue(maxsize=2)
    nodes = {}
    telemetry = {}
    sources = dict.fromkeys([mac] if mac else [])
    errors = []

    stop = threading.Event()
    pending = {}
    selection = (mac, 0)
    generation = 0

    def preview(packets):
        nonlocal selection, generation, decoder
        for raw in packets:
            if raw.startswith(b"STAT "):
                if STATUS.fullmatch(raw):
                    _, addr, mode, level, parent, rssi, passed, drops = raw.decode().split()
                    telemetry[addr] = rssi, passed, drops
                    nodes[addr] = time.monotonic_ns(), mode, int(level), parent
                continue
            try:
                key, ts, side, index, packet = mesh_packet(raw)
            except ValueError:
                continue
            sources.setdefault(key[:12])
            if selection[0] is None:
                selection = (key[:12], 0)
            source, requested = selection
            if key[:12] != source:
                continue
            if requested != generation:
                pending.clear()
                close_decoder(decoder)
                generation = requested
                decoder = start_decoder(generation)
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


    def record():
        try:
            receive(port, staging, float("inf"), stop=stop, preview=preview)
        except Exception as exc:
            errors.append(exc)
            print(f"预览采集中断：{exc}", file=sys.stderr)

    def decode(pipe, token):
        while True:
            data = pipe.read(804*704)
            if len(data) != 804*704:
                if not stop.is_set() and token == selection[1]:
                    errors.append(RuntimeError("decoder stopped"))
                return
            if frames.full():
                try:
                    frames.get_nowait()
                except queue.Empty:
                    pass
            frames.put((token, QImage(data, 804, 704, 804, QImage.Format_Grayscale8).copy()))

    empty_state = (
        '<div align="center">'
        '<p style="margin:0;font-size:16px;color:#f7f3ff;">等待网关视频…</p>'
        '<p style="margin:6px 0 0 0;font-size:12px;color:#ccc6e1;">正在连接网关串口</p>'
        '</div>'
    )

    def draw_mark(painter, rect):
        painter.setRenderHint(QPainter.Antialiasing)
        painter.translate(rect.center())
        painter.scale(rect.width()/28, rect.height()/28)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#718572"))
        for _ in range(6):
            painter.drawRoundedRect(QRectF(-9, -11, 13, 5), 1, 1)
            painter.rotate(60)

    def glyph(name):
        """Draw toolbar icons on a 24-unit grid at double resolution."""
        paths = {
            "pause": [[(8,5),(8,19)], [(16,5),(16,19)]],
            "play": [[(6,4),(19,12),(6,20),(6,4)]],
            "minus": [[(5,12),(19,12)]],
            "plus": [[(5,12),(19,12)],[(12,5),(12,19)]],
            "fit": [[(3,6),(21,6),(21,18),(3,18),(3,6)],[(8,12),(16,12)]],
            "full": [[(4,10),(4,4),(10,4)]],
            "exit": [[(4,10),(10,10),(10,4)]],
            "photo": [[(3,7),(8,7),(10,4),(14,4),(16,7),(21,7),(21,20),(3,20),(3,7)]],
            "expand": [[(15,5),(8,12),(15,19)]],
            "collapse": [[(9,5),(16,12),(9,19)]],
            "save": [[(12,3),(12,15)],[(7,10),(12,15),(17,10)],[(4,16),(4,20),(20,20),(20,16)]],
        }
        pix = QPixmap(48,48)
        pix.fill(Qt.transparent)
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.scale(2,2)
        ink = "#606060" if name in ("expand", "collapse") else "#49453e"
        painter.setPen(QPen(QColor("#ffffff" if name == "save" else ink),
                            3 if name == "pause" else 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        for _ in range(4 if name in ("full", "exit") else 1):
            for points in paths[name]:
                path = QPainterPath()
                path.moveTo(*points[0])
                for point in points[1:]:
                    path.lineTo(*point)
                painter.drawPath(path)
            if name in ("full", "exit"):
                painter.translate(24,0)
                painter.rotate(90)
        if name == "photo":
            painter.drawEllipse(QRectF(8.5,9,7,7))
        painter.end()
        return QIcon(pix)

    class Mark(QWidget):
        def __init__(self):
            super().__init__()
            self.setFixedSize(28, 28)

        def paintEvent(self, event):
            painter = QPainter(self)
            draw_mark(painter, QRectF(self.rect()))

    class NetworkTree(QWidget):
        """按父子关系排列节点，先画普通连线，再覆盖当前视频路径。"""
        ROLE_COLORS = {
            "gateway": ("#fff0bd", "#725320", "#e9ca79"),
            "relay": ("#d6f4e9", "#236052", "#95d9c1"),
            "camera": ("#ffebe3", "#874638", "#efb8a9"),
        }

        def __init__(self, selector, inspect):
            super().__init__()
            self.setObjectName("tree")
            self.selector = selector
            self.inspect = inspect
            self.buttons = {}
            self.edges = []

        def choose(self, addr):
            if addr == "unknown":
                return
            index = self.selector.findData(addr)
            if index >= 0:
                self.selector.setCurrentIndex(index)
            self.inspect(addr)

        def render_nodes(self, snapshot, available, src, now, numbers, compact):
            children = {}
            states = {}
            active = set()
            for addr in sorted(snapshot.keys() | available):
                chain, state = reported_path(snapshot, addr, now)
                states[addr] = state
                if state == "ok":
                    parent = chain[1] if len(chain) > 1 else "host"
                    if addr == src:
                        active.update(chain + ["host"])
                else:
                    parent = "unknown"
                children.setdefault(parent, []).append(addr)

            # Each subtree owns a horizontal span. Parents sit over their children.
            spacing = 49 if compact else 68
            positions = {}
            edges = []
            def place(addr, column, row):
                start = column
                for child in children.get(addr, []):
                    column = place(child, column, row + 1)
                column = max(column, start + 1)
                x = (start + column) * 63
                y = 4 + row * spacing
                positions[addr] = x, y
                for child in children.get(addr, []):
                    cx, cy = positions[child]
                    edges.append((x, y + 36, cx, cy, child in active))
                return column

            columns = place("host", 0, 0)
            height = max(y for _, y in positions.values()) + 50
            # Never draw a link when the reported ancestry cannot be verified.
            if "unknown" in children:
                positions["unknown"] = columns * 63, height
                for i, addr in enumerate(children["unknown"]):
                    positions[addr] = (i % columns) * 126 + 63, height + 46 + (i // columns) * 52
                height = max(y for _, y in positions.values()) + 50
            self.edges = sorted(edges, key=lambda edge: edge[-1])
            for addr in self.buttons.keys() - positions.keys():
                self.buttons.pop(addr).deleteLater()
            for addr, (x, y) in positions.items():
                if addr not in self.buttons:
                    btn = self.buttons[addr] = QPushButton(self)
                    btn.setFocusPolicy(Qt.NoFocus)
                    btn.clicked.connect(lambda checked, key=addr: self.choose(key))
                    btn.show()
                btn = self.buttons[addr]
                btn.setGeometry(x - 50, y, 100, 36)
                tip = ""
                if addr == "host":
                    title = "host"
                elif addr == "unknown":
                    title = "unverified"
                else:
                    _, role, level, parent = snapshot.get(addr, (0, "node", 0, ""))
                    title = "gateway" if role == "gateway" else f"{role} {numbers[addr]:02d}"
                    tip = f"MAC  {addr.upper()}"
                    if level and role != "gateway":
                        tip += f"\nL{level}    {telemetry[addr][0]} dBm\nParent  {parent.upper()}"
                    if states[addr] != "ok":
                        tip += "\n" + states[addr].replace("_", " ")
                btn.setText(title)
                btn.setToolTip(tip)
                btn.setProperty("selectable", addr != "unknown")
                btn.setCursor(Qt.PointingHandCursor if addr != "unknown" else Qt.ArrowCursor)
                if addr == "host":
                    bg, fg, border = "transparent", "#49453e", "transparent"
                elif addr == "unknown" or states[addr] != "ok":
                    bg, fg, border = "#ffe2dc", "#923d3e", "#f6aaa1"
                else:
                    bg, fg, border = self.ROLE_COLORS[role]
                if addr == src:
                    bg, fg, border = "#ffc9b8", "#70362b", "#db8876"
                style = (f"QPushButton {{background:{bg};color:{fg};border:1px solid {border};"
                         "padding:0;font-size:12px;border-radius:9px;}"
                         "QPushButton[selectable=true]:hover {border:1px solid #db8876;}")
                if btn.styleSheet() != style:
                    btn.setStyleSheet(style)
            self.resize(columns * 126, height)
            self.update()

        def paintEvent(self, event):
            painter = QPainter(self)
            painter.setRenderHint(QPainter.Antialiasing)
            for x, top, cx, bottom, active in self.edges:
                mid = (top + bottom) / 2
                path = QPainterPath()
                path.moveTo(x, top)
                path.cubicTo(x, mid + 5, cx, mid - 5, cx, bottom)
                painter.setPen(QPen(QColor("#e68199" if active else "#d9d4ca"), 2 if active else 1.5))
                painter.drawPath(path)

    class Viewer(QMainWindow):

        def __init__(self):
            super().__init__()
            self.setWindowTitle("Argus · 实时图传")
            self.setMinimumSize(640, 420)
            self.resize(min(1140, QApplication.primaryScreen().availableGeometry().width()), min(844, QApplication.primaryScreen().availableGeometry().height()-70))
            icon = QPixmap(64, 64)
            icon.fill(Qt.transparent)
            painter = QPainter(icon)
            draw_mark(painter, QRectF(4, 4, 56, 56))
            painter.end()
            self.setWindowIcon(QIcon(icon))
            self.setStyleSheet("""
                QWidget {color:#403c37;font:13px "Noto Sans CJK SC";}
                QMainWindow, QWidget#root, QFrame#header, QWidget#bar, QFrame#sidebar,
                QScrollArea, QWidget#tree {background:#fffbf3;}
                QFrame#details {background:#f3efe6;border-radius:9px;}
                QFrame#details QLabel {font-size:12px;}
                QPushButton#dismiss {min-height:22px;padding:0 5px;font-size:17px;}
                QLabel#brand {font:bold 17px "DejaVu Sans";letter-spacing:2px;}
                QLabel#camera {color:#70695e;font-size:12px;}
                QLabel#info {font:12px "DejaVu Sans Mono","Noto Sans CJK SC";color:#5d574f;}
                QLabel#link {font-weight:bold;color:#736f67;}
                QLabel#link[state="streaming"] {color:#5e755f;}
                QLabel#info[error="true"], QLabel#link[state="paused"] {color:#a64458;}
                QComboBox {background:transparent;border:0;padding:4px 6px;font-weight:bold;}
                QComboBox:hover {background:#f1ede3;border-radius:6px;}
                QPushButton {color:#49453e;}
                QPushButton:hover {background:#f1ede3;}
                QComboBox QAbstractItemView {background:#fffbf3;selection-background-color:#514d45;}
                QScrollArea {border:none;}
                QScrollArea#stage, QWidget#stageViewport {background:#1b1a18;}
                QLabel#image {background:transparent;color:#e8e3d9;}
                QPushButton {border:none;min-height:34px;padding:0 9px;border-radius:6px;}
                QPushButton:checked {background:#eae6da;}
                QPushButton:pressed {background:#e5dfd2;}
                QPushButton#save {background:#5e755f;color:white;font-weight:bold;padding:0 15px;}
                QPushButton#save:hover {background:#495f4d;}
                QToolTip, QLabel#toast {background:#514d45;color:white;padding:7px 12px;border-radius:6px;}
                QLabel#toast[error="true"] {background:#9c4756;}
                QScrollBar {background:#f2ede4;border:none;}
                QScrollBar:vertical {width:8px;}
                QScrollBar:horizontal {height:8px;}
                QScrollBar::handle {background:#c2bcb2;border-radius:4px;}
                QScrollBar::add-line, QScrollBar::sub-line {width:0;height:0;}
                QScrollBar::add-page, QScrollBar::sub-page {background:transparent;}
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
            header.setContentsMargins(18, 8, 18, 8)
            header.setSpacing(10)
            layout.addWidget(header_bar)
            header.addWidget(Mark())
            brand = QLabel("ARGUS")
            brand.setObjectName("brand")
            header.addWidget(brand)
            self.camera = QLabel("VD55G1   ·   804 × 704")
            self.camera.setObjectName("camera")
            self.camera.setVisible(self.width() >= 780)
            header.addStretch()
            self.info = QLabel()
            self.info.setObjectName("info")
            header.addWidget(self.info)
            self.link = QLabel("正在连接")
            self.link.setObjectName("link")
            self.link.setProperty("state", "idle")
            header.addWidget(self.link)
            self.selector = QComboBox()
            self.selector.setMinimumContentsLength(6)
            self.selector.setMinimumWidth(96)
            self.selector.setSizeAdjustPolicy(QComboBox.AdjustToContents)
            self.selector.setPlaceholderText("等待视频源")
            self.selector.currentIndexChanged.connect(
                lambda _: self.select_source(self.selector.currentData()))
            header.insertWidget(2, self.selector)
            self.next_refresh = 0
            stage = QHBoxLayout()
            stage.setSpacing(0)
            stage.setContentsMargins(0, 0, 0, 0)
            layout.addLayout(stage, 1)
            self.node_numbers = {}
            self.inspected = None
            self.routes = NetworkTree(self.selector, self.inspect_node)
            panel = QFrame()
            panel.setObjectName("sidebar")
            panel.setFixedWidth(282)
            sidebar = QVBoxLayout(panel)
            sidebar.setContentsMargins(6, 14, 6, 12)
            self.network_scroll = QScrollArea()
            self.network_scroll.setAlignment(Qt.AlignCenter)
            self.network_scroll.setWidget(self.routes)
            self.focused_node = None
            sidebar.addWidget(self.network_scroll, 1)
            self.details = QFrame()
            self.details.setObjectName("details")
            card = QVBoxLayout(self.details)
            card.setContentsMargins(12, 5, 10, 10)
            card.setSpacing(2)
            caption = QHBoxLayout()
            self.node_title = QLabel()
            caption.addWidget(self.node_title, 1)
            close = QPushButton("×")
            close.setObjectName("dismiss")
            close.setToolTip("Close details")
            close.clicked.connect(lambda: self.inspect_node(None))
            caption.addWidget(close)
            card.addLayout(caption)
            self.node_info = QLabel()
            self.node_info.setTextFormat(Qt.PlainText)
            self.node_info.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.node_info.setWordWrap(True)
            card.addWidget(self.node_info)
            sidebar.addWidget(self.details)
            self.details.hide()
            panel.hide()
            self.area = QScrollArea()
            self.area.setObjectName("stage")
            self.area.setFrameShape(QFrame.NoFrame)
            self.area.setAlignment(Qt.AlignCenter)
            self.area.setWidgetResizable(False)
            viewport = self.area.viewport()
            viewport.installEventFilter(self)
            viewport.setObjectName("stageViewport")
            viewport.setAttribute(Qt.WA_StyledBackground, True)
            self.image = QLabel(empty_state)
            self.image.setObjectName("image")
            self.image.setAlignment(Qt.AlignCenter)
            self.area.setWidget(self.image)
            stage.addWidget(self.area, 1)
            stage.addWidget(panel)
            controls_bar = QWidget()
            controls_bar.setObjectName("bar")
            controls = QHBoxLayout(controls_bar)
            controls.setContentsMargins(16, 10, 16, 10)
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

            def tool(row, name, tip, action, text=""):
                btn = button(row, text, tip, action, name)
                btn.setIcon(glyph(name))
                btn.setAccessibleName(tip)
                return btn

            self.topology = QPushButton(viewport)
            self.topology.setFixedSize(22, 58)
            self.topology.setCursor(Qt.PointingHandCursor)
            self.topology.setCheckable(True)
            self.topology.setStyleSheet("""
                QPushButton {background:#e6e6e6;padding:0;border-radius:0;
                             border-top-left-radius:7px;border-bottom-left-radius:7px;}
                QPushButton:hover, QPushButton:focus {background:#d6d6d6;}
                QPushButton:pressed {background:#c6c6c6;}
            """)

            def toggle_panel(opened):
                panel.setVisible(opened)
                self.focused_node = None
                label = "Hide topology" if opened else "Show topology"
                self.topology.setIcon(glyph("collapse" if opened else "expand"))
                self.topology.setToolTip(label)
                self.topology.setAccessibleName(label)

            self.topology.toggled.connect(toggle_panel)
            toggle_panel(False)
            self.pause = tool(controls, "pause", "暂停显示，后台继续接收（空格）", self.toggle)
            controls.addWidget(self.camera)
            controls.addStretch()
            tool(controls, "minus", "缩小画面（−）", lambda: self.zoom(.8))
            tool(controls, "fit", "自动缩放（0）· 拓扑展开时铺满，收起时显示完整画面", self.reset)
            button(controls, "1:1", "原始像素（1）", self.original)
            tool(controls, "plus", "放大画面（+）", lambda: self.zoom(1.25))
            controls.addStretch()
            self.full = tool(controls, "full", "全屏（F11）", self.fullscreen)
            tool(controls, "photo", "截图（S）", self.save)
            self.keep = False
            tool(controls, "save", "导出所有机位并保存原始数据（Ctrl+S）", self.save_session, "  保存并关闭")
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
            self.pause.setIcon(glyph("play" if self.paused else "pause"))
            self.pause.setAccessibleName("继续" if self.paused else "暂停")
            self.pause.setToolTip("回到最新画面（空格）" if self.paused else "暂停显示，后台继续接收（空格）")
            if not self.paused:
                self.frame = self.latest
                self.draw()

        def fullscreen(self):
            if self.isFullScreen():
                self.showNormal()
            else:
                self.showFullScreen()
            self.full.setToolTip("退出全屏（F11）" if self.isFullScreen() else "全屏（F11）")
            self.full.setIcon(glyph("exit" if self.isFullScreen() else "full"))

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

        def eventFilter(self, obj, event):
            if event.type() == event.Resize and hasattr(self, "frame"):
                self.topology.move(obj.width() - self.topology.width(),
                                   (obj.height() - self.topology.height()) // 2)
                self.topology.raise_()
                QTimer.singleShot(0, self.draw)
            return super().eventFilter(obj, event)

        def resizeEvent(self, event):
            super().resizeEvent(event)
            if hasattr(self, "camera"):
                self.camera.setVisible(self.width() >= 780)
            if hasattr(self, "frame"):
                QTimer.singleShot(0, self.draw)
            if hasattr(self, "toast"):
                QTimer.singleShot(0, self.place_toast)

        def draw(self):
            if self.frame is None:
                return
            size = self.area.viewport().size()
            if size.isEmpty():
                return
            pix = QPixmap.fromImage(self.frame)
            if self.scale is None:
                # Let the centered label clip overflow without creating scroll bars.
                mode = Qt.KeepAspectRatioByExpanding if self.topology.isChecked() else Qt.KeepAspectRatio
                pix = pix.scaled(size, mode, Qt.SmoothTransformation)
                self.image.resize(size)
            else:
                pix = pix.scaledToWidth(max(1, round(804*self.scale)), Qt.SmoothTransformation)
                self.image.resize(pix.size())
            self.image.setPixmap(pix)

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

        def select_source(self, addr):
            nonlocal selection
            if not addr or addr == selection[0]:
                return
            selection = (addr, selection[1] + 1)
            self.frame = self.latest = None
            self.image.setText("等待新机位画面…")
            self.image.adjustSize()
            self.start = time.monotonic()
            self.last = self.count = self.fps = self.next_refresh = 0
            if self.paused:
                self.toggle()

        def inspect_node(self, addr):
            self.inspected = addr
            self.details.setVisible(addr is not None)
            self.focused_node = None
            self.refresh_routes()

        def refresh_details(self, snapshot, now):
            addr = self.inspected
            self.node_title.setText(f"<b>{self.routes.buttons[addr].text()}</b>")
            if addr == "host":
                self.node_info.setText(f"USB   {port}\nVideo sources   {self.selector.count()}")
                return
            lines = [f"MAC   {addr.upper()}"]
            if addr in snapshot:
                seen, role, level, parent = snapshot[addr]
                rssi, passed, drops = telemetry[addr]
                chain, state = reported_path(snapshot, addr, now)
                route = f"{len(chain)-1} hops" if state == "ok" else state.replace("_", " ")
                if role == "gateway":
                    lines.append(f"USB   host     ·     L{level}")
                else:
                    lines.append(f"Parent   {parent.upper()}     ·     {rssi} dBm")
                    lines.append(f"L{level}     ·     {route}")
                lines.append(f"Passed   {passed}     ·     Drops   {drops}")
                age = (now - seen) / 1e9
                lines.append(f"Heartbeat   {age:.1f}s ago" + ("   ·   stale" if age > 3 else ""))
            else:
                lines.append("Waiting for heartbeat")
            self.node_info.setText("\n".join(lines))

        def refresh_routes(self):
            snapshot = nodes.copy()
            now = time.monotonic_ns()
            available = sources.copy()
            for addr in (*available, *snapshot):
                if addr not in self.node_numbers and (addr in available or snapshot[addr][1] != "gateway"):
                    self.node_numbers[addr] = len(self.node_numbers) + 1
            for addr in available:
                if self.selector.findData(addr) < 0:
                    self.selector.addItem(f"机位 {self.node_numbers[addr]:02d}", addr)
                    self.selector.setItemData(self.selector.count()-1, addr, Qt.ToolTipRole)
            src = selection[0]
            if src and self.selector.currentIndex() < 0:
                self.selector.setCurrentIndex(self.selector.findData(src))
            self.selector.setToolTip(src or "等待视频源")
            self.routes.render_nodes(snapshot, set(available), src, now, self.node_numbers,
                                     self.inspected is not None)
            if self.inspected:
                self.refresh_details(snapshot, now)
            selected = self.routes.buttons.get(self.inspected or src)
            if selected and self.routes.isVisible():
                focus = (self.inspected or src, selected.pos())
                if focus != self.focused_node:
                    self.network_scroll.ensureWidgetVisible(selected, 8, 8)
                    self.focused_node = focus

        def update_video(self):
            now = time.monotonic()
            try:
                token, frame = frames.get_nowait()
                if token != selection[1]:
                    return
                self.latest = frame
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
            if now >= self.next_refresh:
                self.refresh_routes()
                self.next_refresh = now + .25
            src = selection[0]
            _, _, level, parent = nodes.get(src, (0, "", 0, "—"))
            chain, state = reported_path(nodes, src, time.monotonic_ns())
            route = f"{len(chain)-1} 跳" if state == "ok" else "待确认"
            rssi = telemetry[src][0] if state == "ok" else "—"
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
            rate = f"{self.fps:.1f}" if self.fps or not self.count else "—"
            self.info.setText("连接异常" if has_error else
                              f"{route}  ·  {rssi} dBm  ·  {rate} fps")
            self.info.setToolTip(str(errors[0]) if has_error else
                                 f"视频源   {src or '—'}\n父节点   {parent}\n网络层级   {level or '—'}")

    app = QApplication([])
    def start_decoder(token):
        proc = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-probesize", "32",
            "-analyzeduration", "0", "-threads", "1", "-f", "h264", "-i", "pipe:0",
            "-pix_fmt", "gray", "-vsync", "0", "-f", "rawvideo", "pipe:1"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        threading.Thread(target=decode, args=(proc.stdout, token), daemon=True).start()
        return proc

    def close_decoder(proc):
        proc.kill()
        proc.wait()
        try:
            proc.stdin.close()
        except BrokenPipeError:
            pass

    decoder = start_decoder(generation)
    viewer = Viewer()
    worker = None
    try:
        DATA.mkdir(mode=0o700, exist_ok=True)
        # 临时目录与归档放在同一文件系统，保存时只需重命名。
        temp = Path(tempfile.mkdtemp(prefix=".preview-", dir=DATA))
        staging = temp / "preview"
        worker = threading.Thread(target=record)
        worker.start()
        viewer.show()
        code = app.exec_()
    finally:
        stop.set()
        decoder.kill()
        if worker and worker.ident is not None:
            worker.join()
        close_decoder(decoder)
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
