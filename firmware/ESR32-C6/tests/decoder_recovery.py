"""A decoder consuming H.264 without producing output must be replaced."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QMainWindow
from mesh import packets
import meshvision


def run(tmp):
    data = list(packets(tmp))
    children = []
    launch = subprocess.Popen

    def start(args, **kwargs):
        if not children:
            # Drain stdin so the ordinary write timeout cannot trigger.
            args = [sys.executable, "-c", "import os\nwhile os.read(0, 65536): pass"]
        child = launch(args, **kwargs)
        children.append(child)
        return child

    def receive(port, dest, seconds, *, stop, preview, on_port, **kwargs):
        on_port(True)
        while not stop.wait(.08):
            preview(data)

    recovered = []
    show = QMainWindow.show

    def inspect(window):
        show(window)
        def check():
            if window.latest is not None:
                recovered.append(window.latest.size())
                window.close()
            else:
                QTimer.singleShot(50, check)
        QTimer.singleShot(50, check)
        QTimer.singleShot(8000, window.close)

    with patch.object(meshvision, "DATA", tmp), patch.object(meshvision, "receive", receive), \
            patch.object(subprocess, "Popen", start), patch.object(QMainWindow, "show", inspect):
        before = time.monotonic()
        assert meshvision.main(["--port", "mock"]) == 0
        assert time.monotonic() - before >= 3
    assert len(children) == 2 and all(c.poll() is not None for c in children)
    assert recovered and (recovered[0].width(), recovered[0].height()) == (804, 704)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        run(Path(folder))
