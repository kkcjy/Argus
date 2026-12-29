"""Verify Argus multi-source MP4 export and discard with a virtual gateway and offscreen Qt."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import tty

os.environ["QT_QPA_PLATFORM"] = "offscreen"
from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QPushButton, QMainWindow
from mesh import packets, envelope
import meshvision


def run(tmp, keep):
    meshvision.DATA = tmp / "data"
    master, slave = os.openpty()
    tty.setraw(slave)
    data = list(packets(tmp))
    wire = envelope(b"STAT 001122334455 gateway 1 000000000000 0 10 0")
    wire += envelope(b"STAT 001122334466 relay 2 001122334455 -45 10 0")
    wire += envelope(b"STAT 020304050607 relay 3 001122334466 -50 10 0")
    wire += envelope(b"STAT 040304050607 camera 4 020304050607 -55 10 0")
    wire += envelope(b"STAT 112233445566 relay 2 001122334455 -63 10 0")
    switched = threading.Event()
    for p in data:
        wire += envelope(p) + envelope(p[:16] + b"\x04" + p[17:])

    def send():
        time.sleep(.15)
        for batch in range(2):
            for _ in range(4):
                os.write(master, wire)
            if batch == 0:
                switched.wait(2)
            else:
                time.sleep(.55)
        # A final frame inside the receiver's 500 ms reorder window.

        os.write(master, b"".join(envelope(p[:4] + b"\xff" * 4 + p[8:]) for p in data))

    shown = []
    state = {"keep": keep}
    original = QMainWindow.show

    def show(window):
        original(window)
        shown.append(window.routes.isHidden() or not window.routes.isVisible())
        window.topology.click()

        def switch():
            if window.latest is None:
                QTimer.singleShot(50, switch)
                return
            window.refresh_routes()
            shown.append(window.routes.isVisible() and window.latest is not None and window.selector.count() == 2)
            tree = window.routes
            path = ["host", "001122334455", "001122334466", "020304050607", "040304050607"]
            branch = tree.buttons["112233445566"]
            nodes = [tree.buttons[key] for key in path]
            shown.append(all(a.y() < b.y() for a, b in zip(nodes, nodes[1:]))
                         and nodes[2].y() == branch.y()
                         and not nodes[2].geometry().intersects(branch.geometry())
                         and [node.text() for node in nodes] ==
                         ["host", "gateway", "relay 03", "relay 01", "camera 02"]
                         and branch.text() == "relay 04")
            nodes[0].click()
            shown.append(os.ttyname(slave) in window.node_info.text())
            nodes[1].click()
            shown.append("001122334455" in window.node_info.text()
                         and "USB   host" in window.node_info.text())
            branch.click()
            shown.append("112233445566" in window.node_info.text()
                         and window.selector.currentData() == path[-2])
            window.findChild(QPushButton, "dismiss").click()
            shown.append(window.details.isHidden())
            tree.buttons[path[-1]].click()
            shown.append("Parent   020304050607" in window.node_info.text()
                         and "-55 dBm" in window.node_info.text())
            switched.set()
            shown.append(window.latest is None)
        QTimer.singleShot(500, switch)

        def finish():
            shown.append(window.latest is not None and window.selector.currentData() == "040304050607"
                         and window.selector.currentText() == "机位 02"
                         and sum(edge[-1] for edge in window.routes.edges) == 4)
            arrow = window.topology
            viewport = window.area.viewport()
            shown.append(arrow.x() + arrow.width() == viewport.width()
                         and arrow.y() == (viewport.height() - arrow.height()) // 2)
            pix = window.image.pixmap()
            shown.append(pix is not None and window.image.size() == viewport.size()
                         and pix.width() >= viewport.width() and pix.height() >= viewport.height())
            state.update(camera=window.selector.currentData(), label=window.selector.currentText(),
                         has_frame=window.latest is not None, edges=window.routes.edges,
                         viewport=viewport.size(), image=window.image.size(), pixmap=pix.size() if pix is not None else None)
            arrow.click()
            shown.append(not window.routes.isVisible())
            if keep:
                window.findChild(QPushButton, "save").click()
            else:
                window.close()
        QTimer.singleShot(1850, finish)

    QMainWindow.show = show
    threading.Thread(target=send, daemon=True).start()
    try:
        args = ["--port", os.ttyname(slave)]
        assert meshvision.main(args) == 0
    finally:
        QMainWindow.show = original
        os.close(slave)
        os.close(master)
    checks = ("initial visibility", "source discovery", "tree layout", "host details",
              "gateway details", "branch selection", "dismiss", "camera details",
              "clear old frame", "selected stream and routes", "arrow position",
              "image coverage", "collapse")
    failed = [name for name, ok in zip(checks, shown) if not ok]
    assert len(shown) == len(checks) and not failed, (failed, shown, state)
    assert not list(meshvision.DATA.glob(".preview-*"))
    if keep:
        dest, = meshvision.DATA.glob("*/preview")
        result = json.loads((dest / "summary.json").read_text())
        assert result["complete"] == 3
        assert "camera" in (dest / "nodes.csv").read_text()
        movies = list(dest.glob("*.mp4"))
        assert len(movies) == 2
        for key, counts in result["streams"].items():
            movie = dest / (key + ".mp4")
            info = json.loads(subprocess.check_output([
                "ffprobe", "-v", "error", "-count_frames", "-of", "json",
                "-show_entries", "stream=width,height,nb_read_frames", str(movie)]))
            stream, = info["streams"]
            assert (stream["width"], stream["height"]) == (804, 704)
            assert int(stream["nb_read_frames"]) == counts["complete"]
            for name in ("top.h264", "bottom.h264", "delivery.csv"):
                assert (dest / key / name).stat().st_size
    else:
        assert not list(meshvision.DATA.iterdir())


if __name__ == "__main__":
    for keep in (True, False):
        with tempfile.TemporaryDirectory() as directory:
            run(Path(directory), keep)
