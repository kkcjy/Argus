"""Argus Bee telemetry and single-aircraft command lease."""
import binascii
from dataclasses import dataclass
import hmac
import math
from pathlib import Path
import secrets
import struct
import threading
import time

KEY = Path(__file__).resolve().parents[1] / "firmware/.local/flight.key"
STATUS = struct.Struct("<4sI3H7hIBH")
COMMAND = struct.Struct("<4sIIB")
COLUMNS = "host_ns stream tick_ms flags mv z_cm vx_cm_s vy_cm_s vz_cm_s yaw_1e4rad rate_1e4rad_s pitch_1e4rad roll_1e4rad ack result".split()
LOCKED, CRTP, FLYING, ARMED, CRASH, LOW, VALID, FLOW, OWNED, CAN_ARM, READ_ONLY, LANDING, LEGACY = (
    1 << i for i in range(13))
KEEP, ARM, TAKEOFF, LAND, XP, XM, YP, YM, UP, DOWN, LEFT, RIGHT, DISARM, STOP = range(14)
LABELS = ("保持", "解锁", "起飞", "降落", "前", "后", "左", "右", "上升", "下降",
          "左转", "右转", "上锁", "紧急停机")


@dataclass(frozen=True)
class State:
    ns: int
    identity: bytes
    tick: int
    flags: int
    mv: int
    motion: tuple
    ack: int
    result: int

    @property
    def stream(self):
        return self.identity[:6].hex() + "-" + self.identity[6:].hex()

    def fresh(self):
        return 0 <= time.monotonic_ns() - self.ns < 350_000_000

    def row(self):
        return (self.ns, self.stream, self.tick, self.flags, self.mv, *self.motion, self.ack, self.result)

    def summary(self):
        if not self.fresh():
            return "遥测超时 · 请检查 UART 和 Mesh"
        z, vx, vy, vz, yaw, rate, pitch, roll = self.motion
        yaw, rate, pitch, roll = (math.degrees(x/10000) for x in (yaw, rate, pitch, roll))
        battery = f"{self.mv/1000:.2f} V" if self.mv else "—"
        f = self.flags
        mode = "Bee 旧版 · 只读" if f & LEGACY else "只读" if f & READ_ONLY else "已认证"
        info = [name for bit, name in ((ARMED,"已解锁"), (FLYING,"飞行中"), (LANDING,"降落中"),
                (FLOW,"Flow"), (CRTP,"CRTP"), (LOW,"低电量"), (LOCKED,"锁定"), (CRASH,"碰撞"),
                (CAN_ARM,"允许解锁")) if f & bit]
        motion = (f"高度   {z/100:.2f} m\n速度   {vx} / {vy} / {vz} cm/s\n"
                  f"横滚   {roll:.1f}°    俯仰   {pitch:.1f}°\n航向   {yaw:.1f}°    {rate:.1f}°/s"
                  if f & VALID else "等待有效姿态")
        return f"UART 在线 · {mode}\n电池   {battery}\n{motion}\n" + " · ".join(info)


def can_arm(row):
    required = FLOW | VALID | CAN_ARM
    return (row.fresh() and row.mv > 0 and row.flags & required == required and
            not row.flags & (LOCKED | CRTP | CRASH | LOW | OWNED | ARMED | FLYING | READ_ONLY | LEGACY))


def takeoff_block(row):
    if not row or not row.fresh():
        return "等待遥测"
    for mask, reason in ((READ_ONLY | LEGACY, "只读遥测"), (LOW, "低电量"),
                         (CRASH | LOCKED, "飞控保护"), (CRTP | OWNED, "已有控制源"),
                         (ARMED | FLYING | LANDING, "请确认已落地并上锁")):
        if row.flags & mask:
            return reason
    if not row.flags & FLOW:
        return "等待 Flow 初始化"
    if not row.flags & VALID:
        return "等待有效姿态"
    if row.motion[0] > 10:
        return "估计高度超过 10 cm"
    return "" if can_arm(row) else "等待飞控许可"


def parse(packet, ns, key):
    if len(packet) != STATUS.size + 50:
        return None
    magic, tick, flags, mv, *values, ack, result, crc = STATUS.unpack_from(packet)
    if magic != b"AFT1" or binascii.crc_hqx(packet[:STATUS.size-2], 0) != crc:
        return None
    if flags & READ_ONLY:
        if any(packet[-32:]):
            return None
    elif not key or not hmac.compare_digest(packet[-32:], hmac.digest(key, packet[:-32], "sha256")):
        return None
    return State(ns, packet[-50:-40], tick, flags, mv, tuple(values), ack, result)


class Link:
    def __init__(self, key=None):
        if key is None and KEY.is_file():
            key = KEY.read_bytes()
        self.key = key if key and len(key) == 32 else None
        self.lock = threading.RLock()
        self.latest = {}
        self.target = None
        self.confirmed = False
        self.pending = self.sent = None
        self.permit_until = self.invalid = 0
        self.message = ""
        self.ending = False
        self.launch_pending = False
        self.busy_until = self.move_until = 0

    def climbing(self, now=None):
        return (time.monotonic() if now is None else now) < self.busy_until

    def stepping(self, now=None):
        return (time.monotonic() if now is None else now) < self.move_until

    def launch(self, row):
        # One explicit confirmation authorizes only this session and this ARM exchange.
        with self.lock:
            latest = self.latest.get(row.stream[:12])
            if (not latest or latest.identity != row.identity or takeoff_block(latest)
                    or time.monotonic() >= self.permit_until or not self.request(latest, ARM)):
                return False
            self.launch_pending = True
            self.message = "起飞准备 · 等待飞控许可"
            return True

    def expire(self, reason):
        with self.lock:
            self.target = self.pending = self.sent = None
            self.confirmed = False
            self.launch_pending = False
            self.permit_until = 0
            self.busy_until = self.move_until = 0
            self.message = reason

    def request(self, row, op):
        with self.lock:
            if not row.fresh() or not self.key or row.flags & READ_ONLY:
                return False
            if op == ARM:
                if self.target or not can_arm(row):
                    return False
                self.ending = False
                self.target = row.identity
                self.owner = secrets.randbelow(0xffffffff)+1
            elif row.identity != self.target or not self.confirmed:
                return False
            if (self.pending == STOP or self.sent and self.sent[1] == STOP) and op != STOP:
                return False
            if (self.ending or self.pending or self.sent) and op not in (STOP, LAND, DISARM):
                return False
            if op in (XP, XM, YP, YM, UP, DOWN, LEFT, RIGHT) and (self.climbing() or self.stepping()):
                return False
            if op in (STOP, LAND, DISARM):
                self.launch_pending = False
                self.ending = True
            self.pending, self.sent = op, None
            self.deadline = time.monotonic() + .30
            self.message = LABELS[op] + " · 等待回执"
            return True

    def ingest(self, packet, ns):
        row = parse(packet, ns, self.key)
        if row is None:
            self.invalid += 1
            return None, None
        addr = row.stream[:12]
        with self.lock:
            old = self.latest.get(addr)
            if old and old.identity == row.identity and old.fresh():
                if not 0 < ((row.tick-old.tick) & 0xffffffff) < 0x80000000:
                    return None, None
            self.latest[addr] = row
            if self.target != row.identity:
                if self.target and self.target[:6] == row.identity[:6]:
                    self.expire("目标已重启 · 请核实实机")
                return row, None
            if row.flags & READ_ONLY or not row.fresh() or not old or not old.fresh():
                self.expire("遥测中断 · 请核实实机")
                return row, None
            return row, self.reply(row, packet[-50:-32])

    def reply(self, row, challenge):
        now = time.monotonic()
        if self.pending == ARM and takeoff_block(row):
            self.expire("起飞条件变化 · 已取消")
            return
        if self.sent and row.ack == self.sent[0]:
            op = self.sent[1]
            self.sent = None
            self.message = LABELS[op] + (" · 已拒绝" if row.result else " · 已接收")
            if op == ARM:
                self.confirmed = not row.result and bool(row.flags & OWNED)
                if not self.confirmed:
                    self.expire("飞控未确认解锁")
                    return
                if self.launch_pending:
                    self.launch_pending = False
                    required = ARMED | FLOW | VALID
                    unsafe = LOW | LOCKED | CRASH | FLYING | LANDING | CRTP | LEGACY
                    if (now > self.deadline or now >= self.permit_until or row.motion[0] > 10
                            or not row.mv or row.flags & unsafe or row.flags & required != required):
                        self.ending = True
                        self.message = "起飞取消 · 请确认上锁"
                        return
                    self.request(row, TAKEOFF)
            elif op == TAKEOFF and row.result:
                self.ending = True
                self.message = "起飞被拒绝 · 停止续约，请确认上锁"
            elif op == TAKEOFF:
                # Matches the flight controller's 2.1 s takeoff trajectory busy window.
                self.busy_until = now + 2.1
            elif op in (XP, XM, YP, YM, UP, DOWN, LEFT, RIGHT):
                # Matches the flight controller's 0.65 s GoTo busy window.
                self.move_until = now + .65
        if self.confirmed and not row.flags & OWNED:
            self.expire(self.message + " · 控制已结束" if self.ending else "控制权已释放 · 请核实实机")
            return
        if (self.sent or self.pending) and now > self.deadline:
            if not self.confirmed:
                self.expire("解锁超时 · 请核实实机")
                return
            if self.sent and self.sent[1] == TAKEOFF:
                self.ending = True
            self.message = "指令超时 · 请核实实机"
            self.sent = self.pending = None
        op = self.pending or KEEP
        if op not in (LAND, STOP, DISARM) and now >= self.permit_until:
            self.pending = None
            if not self.confirmed:
                self.expire("画面中断")
            return
        # Never overwrite an unacknowledged action with a heartbeat at the gateway.
        if op == KEEP and (not self.confirmed or self.sent or self.ending):
            return
        if op != KEEP:
            self.sent, self.pending = (row.tick, op), None
        cmd = COMMAND.pack(b"AFC1", row.tick, self.owner, op)
        cmd += struct.pack("<H", binascii.crc_hqx(cmd, 0)) + challenge
        return cmd + hmac.digest(self.key, cmd, "sha256")
