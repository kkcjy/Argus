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
    wire = envelope(b"STAT 020304050607 camera 2 001122334455 -50 10 0")
    for p in data:
        wire += envelope(p) + envelope(p[:16] + b"\x04" + p[17:])

    def send():
        time.sleep(.15)
        for _ in range(4):
            os.write(master, wire)
        # A final frame inside the receiver's 500 ms reorder window.
        time.sleep(.8)
        os.write(master, b"".join(envelope(p[:4] + b"\xff" * 4 + p[8:]) for p in data))

    shown = []
    original = QMainWindow.show

    def show(window):
        original(window)
        def finish():
            shown.append(window.latest is not None)
            if keep:
                window.findChild(QPushButton, "save").click()
            else:
                window.close()
        QTimer.singleShot(1200, finish)

    QMainWindow.show = show
    threading.Thread(target=send, daemon=True).start()
    try:
        args = ["--port", os.ttyname(slave)]
        assert meshvision.main(args) == 0
    finally:
        QMainWindow.show = original
        os.close(slave)
        os.close(master)
    assert shown == [True]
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
