"""Test Argus RTP reassembly and gateway reconnection with cc, FFmpeg and Linux PTYs."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import tty

project = Path(__file__).resolve().parents[1]
host = project.parents[1] / "host"
sys.path.insert(0, str(host))
from meshvision import envelope, receive, reported_path


def packets(tmp):
    exe = tmp / "packetize"
    subprocess.run(["cc", "-Wall", "-Werror", "-I", project / "main", project / "main/video.c",
                    project / "tests/packetize.c", "-o", exe], check=True)
    h264 = subprocess.check_output(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i",
                                    "testsrc2=size=804x352", "-frames:v", "1", "-c:v", "libx264",
                                    "-qp", "12", "-f", "h264", "-"])
    assert len(h264) > 14892
    raw = subprocess.check_output([exe], input=h264)
    while raw:
        n = int.from_bytes(raw[:2], "big")
        assert 28 < n <= 1200
        yield raw[2:2+n]
        raw = raw[2+n:]


def run(tmp):
    data = list(packets(tmp))
    old_master, old_slave = os.openpty()
    port = tmp / "gateway"
    port.symlink_to(os.ttyname(old_slave))
    master, slave = os.openpty()
    tty.setraw(slave)

    def send():
        time.sleep(.15)
        os.close(old_master)
        port.unlink()
        port.symlink_to(os.ttyname(slave))
        time.sleep(.7)
        wire = envelope(b"STAT 020304050607 relay 3 001122334455 -62 90 0")
        wire += envelope(b"STAT 020304050608 camera 4 001122334455 -61 12 0")
        wire += envelope(b"STAT 020304050609 gateway 1 000000000000 -60 3 0")
        wire += envelope(b"DIAG 020304050608 5 -1")
        for p in reversed(data):
            # Same SSRC and timestamp, different full MAC or boot session.
            wire += envelope(p) * 2
            wire += envelope(p[:16] + b"\x04" + p[17:])
            if p != data[0]:
                wire += envelope(p[:25] + b"\x02" + p[26:])
        while wire:
            wire = wire[os.write(master, wire):]

    writer = threading.Thread(target=send, daemon=True)
    writer.start()
    dest = tmp / "rx"
    result = receive(port, dest, 2.0)
    os.close(old_slave)
    assert result["usb_retries"] >= 1
    writer.join(timeout=1)
    os.close(slave)
    os.close(master)
    streams = result["streams"]
    assert result["complete"] == 2 and len(streams) == 3, result
    assert streams["020304050607-00000002"]["incomplete"] == 1
    assert streams["020304050607-00000001"]["duplicates"] == len(data)
    assert "020304050608,5,-1" in (dest / "diagnostics.csv").read_text()
    nodes = (dest / "nodes.csv").read_text()
    assert "001122334455" in nodes
    assert all(mode in nodes for mode in ("gateway", "relay", "camera"))
    assert "unknown_parent" in (dest / "paths.csv").read_text()
    print(result)


def topology():
    """Check reported parent chains and a two-hop to direct transition without radios."""
    nodes = {"g": (0, "gateway", 1, "0"), "r": (0, "relay", 2, "g"),
             "c": (0, "relay", 3, "r")}
    assert reported_path(nodes, "c", 0) == (["c", "r", "g"], "ok")
    nodes["r"] = (1, "relay", 2, "c")
    assert reported_path(nodes, "c", 1)[1] == "loop"
    nodes["r"] = (2, "camera", 2, "g")
    assert reported_path(nodes, "c", 2)[1] == "leaf_parent"
    nodes["c"] = (3, "relay", 2, "g")
    assert reported_path(nodes, "c", 3) == (["c", "g"], "ok")
    nodes["c"] = (4_000_000_000, "relay", 2, "g")
    assert reported_path(nodes, "c", 4_000_000_000)[1] == "stale_parent"
    nodes["g"] = (4_000_000_000, "gateway", 2, "0")
    assert reported_path(nodes, "c", 4_000_000_000)[1] == "level_mismatch"


if __name__ == "__main__":
    topology()
    with tempfile.TemporaryDirectory() as directory:
        run(Path(directory))
