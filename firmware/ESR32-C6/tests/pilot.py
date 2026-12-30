"""Virtual CF21BL + C6 test. Runs offline and creates no serial connections to hardware."""
import binascii
import hmac
import os
from pathlib import Path
import select
import struct
import tempfile
import threading
import time
import tty

os.environ["QT_QPA_PLATFORM"] = "offscreen"
from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QMainWindow, QMessageBox
from mesh import packets, envelope
import meshvision
import flight as fc

KEY = bytes(range(32))
A = bytes.fromhex("02030405060700000001")
B = bytes.fromhex("04030405060700000001")
READY = fc.FLOW | fc.VALID | fc.CAN_ARM


def report(tick, identity=A, flags=READY, ack=0, result=0, height=5):
    frame = fc.STATUS.pack(b"AFT1", tick, flags, 4020, height, 2, -3, 0, 100, 3, 6, 8, ack, result, 0)[:-2]
    body = frame + struct.pack("<H", binascii.crc_hqx(frame, 0)) + identity + struct.pack("<Q", tick)
    return body + (bytes(32) if flags & fc.READ_ONLY else hmac.digest(KEY, body, "sha256"))


def check():
    link = fc.Link(KEY)
    def feed(*args):
        return link.ingest(report(*args), time.monotonic_ns())
    assert not fc.parse(report(1), 1, bytes(32))
    assert not fc.can_arm(feed(1,A,READY|fc.READ_ONLY)[0])
    a, _ = feed(50)
    assert a.stream == "020304050607-00000001"
    assert a.motion[:4] == (5, 2, -3, 0)
    link.permit_until = time.monotonic() + 1
    assert link.request(a, fc.ARM)
    assert feed(70, B)[1] is None
    assert feed(50) == (None, None)
    cmd = feed(100)[1]
    assert cmd[15:25] == A and cmd[12] == fc.ARM and len(cmd) == 65
    assert cmd[25:33] == struct.pack("<Q",100)
    active = fc.ARMED | fc.OWNED | fc.FLOW | fc.VALID
    row, _ = feed(150, A, active, 100)
    assert link.confirmed and link.request(row, fc.TAKEOFF)
    assert not link.request(feed(180,B)[0], fc.LAND)
    assert feed(200,A,active)[1][12] == fc.TAKEOFF
    assert feed(250,A,active,200,1)[1] is None and link.ending
    assert "拒绝" in link.message
    link.expire("disconnect")
    assert not link.request(row,fc.TAKEOFF)
    assert feed(300,A,active)[1] is None


def busy_windows():
    link = fc.Link(KEY)
    def feed(*args):
        return link.ingest(report(*args), time.monotonic_ns())
    link.permit_until = time.monotonic() + 1
    row, _ = feed(50)
    assert link.request(row, fc.ARM)
    assert feed(100)[1][12] == fc.ARM
    active = fc.ARMED | fc.OWNED | fc.FLOW | fc.VALID
    row, _ = feed(150, A, active, 100)
    assert link.request(row, fc.TAKEOFF)
    assert feed(200, A, active)[1][12] == fc.TAKEOFF
    row, _ = feed(250, A, active | fc.FLYING, 200)
    assert link.climbing() and not link.request(row, fc.XP)
    link.busy_until = 0
    assert link.request(row, fc.XP)
    row, cmd = feed(300, A, active | fc.FLYING, 200)
    assert cmd[12] == fc.XP
    row, _ = feed(400, A, active | fc.FLYING, 300)
    assert link.stepping() and not link.request(row, fc.XM)
    link.move_until = 0
    assert link.request(row, fc.XM)


def abort_launch():
    active = fc.ARMED | fc.OWNED | fc.FLOW | fc.VALID
    for case in ("high", "video", "denied", "late", "low", "restart", "unarmed"):
        link = fc.Link(KEY)
        def feed(*args):
            return link.ingest(report(*args), time.monotonic_ns())
        link.permit_until = time.monotonic() + 1
        if case == "high":
            assert not link.launch(feed(50,A,READY,0,0,11)[0])
            continue
        assert link.launch(feed(50)[0])
        assert feed(100)[1][12] == fc.ARM
        if case == "video":
            link.permit_until = 0
        if case == "late":
            link.deadline = 0
        flags = active | fc.LOW if case == "low" else active
        if case == "unarmed":
            flags &= ~fc.ARMED
        identity = A[:-1] + b"\x02" if case == "restart" else A
        assert feed(150,identity,flags,100,int(case=="denied"))[1] is None
        link.permit_until = time.monotonic() + 1
        assert feed(200,identity,active,100)[1] is None


def run(tmp):
    meshvision.DATA = tmp / "data"
    fc.KEY = tmp / "test.key"
    fc.KEY.write_bytes(KEY)
    master, slave = os.openpty()
    tty.setraw(slave)
    data = list(packets(tmp))
    commands = []
    done = threading.Event()
    cut_video = threading.Event()

    def emulate():
        decoder = meshvision.Decoder()
        time.sleep(.1)
        tick, ack, flags = 0, 0, READY
        while not done.is_set():
            tick += 50
            wire = envelope(report(tick,A,flags,ack)) + envelope(report(tick,B))
            for p in ([] if cut_video.is_set() else data):
                wire += envelope(p) + envelope(p[:16] + B[:6] + p[22:])
            os.write(master, wire)
            if select.select([master], [], [], .04)[0]:
                for cmd in decoder.feed(os.read(master,4096)):
                    if cmd[15:25] != A or cmd[-32:] != hmac.digest(KEY,cmd[:-32],"sha256"):
                        commands.append(-1)
                        continue
                    op = cmd[12]
                    commands.append(op)
                    if op:
                        ack = int.from_bytes(cmd[4:8],"little")
                    if op == fc.ARM:
                        flags = fc.ARMED | fc.OWNED | fc.VALID | fc.FLOW
                    if op == fc.TAKEOFF:
                        flags |= fc.FLYING
                    if op == fc.LAND:
                        flags = READY
            time.sleep(.01)

    results = []
    original, question = QMainWindow.show, QMessageBox.question
    def layout_ok(w):
        grid = w.dpad.layout()
        for row, col, op, label in (
            (0, 1, fc.XP, "前"), (1, 0, fc.YP, "左"), (1, 2, fc.YM, "右"), (2, 1, fc.XM, "后"),
        ):
            item = grid.itemAtPosition(row, col)
            if item is None or item.widget() is not w.actions[op] or item.widget().text() != label:
                return False
        for op, label in ((fc.UP, "上升"), (fc.DOWN, "下降"),
                          (fc.LEFT, "左转"), (fc.RIGHT, "右转")):
            if w.actions[op].text() != label or not w.movement.isAncestorOf(w.actions[op]):
                return False
        return True
    def show(w):
        original(w)
        w.pilot_button.click()
        results.append(layout_ok(w))
        def interact():
            if not commands and w.actions[fc.TAKEOFF].isEnabled():
                w.actions[fc.TAKEOFF].click()
            if fc.KEEP in commands and not cut_video.is_set():
                results.append(not w.actions[fc.XP].isEnabled() and "起飞中" in w.reply.text())
                cut_video.set()
                results.append(fc.ARM not in w.actions and fc.DISARM not in w.actions)
                results.append(not w.selector.isEnabled() and "4.02 V" in w.instruments.text())
                w.topology.setChecked(True)
                w.refresh_routes()
                w.routes.buttons[B[:6].hex()].click()
                results.append(w.selector.currentData() == A[:6].hex() and w.pilot.isVisible())
                def verify_loss():
                    count = len(commands)
                    results.append("视频中断" in w.reply.text() and "4.02 V" in w.instruments.text())
                    def land():
                        results.append(len(commands) == count and w.actions[fc.LAND].isEnabled())
                        w.actions[fc.LAND].click()
                    QTimer.singleShot(150, land)
                QTimer.singleShot(750, verify_loss)
            if fc.LAND in commands and w.selector.isEnabled():
                w.routes.buttons[B[:6].hex()].click()
                results.append(w.selector.currentData() == B[:6].hex())
                w.close()
                return
            QTimer.singleShot(100,interact)
        QTimer.singleShot(350,interact)
        QTimer.singleShot(4500,w.close)
        QTimer.singleShot(5500,meshvision_test_timeout)
    def meshvision_test_timeout():
        from PyQt5.QtWidgets import QApplication
        QApplication.instance().exit(1)
    QMainWindow.show = show
    def unexpected_question(*args):
        raise AssertionError("Takeoff must not open a confirmation dialog")

    QMessageBox.question = unexpected_question
    radio = threading.Thread(target=emulate, daemon=True)
    radio.start()
    try:
        assert meshvision.main(["--port", os.ttyname(slave)]) == 0
        assert results and all(results) and commands[0] == fc.ARM and commands[-1] == fc.LAND and commands.count(fc.TAKEOFF) == 1
        assert -1 not in commands
    finally:
        done.set()
        radio.join(timeout=1)
        QMainWindow.show, QMessageBox.question = original, question
        os.close(master)
        os.close(slave)


if __name__ == "__main__":
    check()
    busy_windows()
    abort_launch()
    with tempfile.TemporaryDirectory() as path:
        run(Path(path))
    print("flight link and selected-aircraft UI passed")
