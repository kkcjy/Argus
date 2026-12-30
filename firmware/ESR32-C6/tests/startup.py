"""Host before gateway, delayed camera, and USB re-enumeration on Linux PTYs."""
from collections import Counter
import os
import threading
import time
import tty
from unittest.mock import patch

from mesh import envelope
import meshvision


def transient_usb():
    master, slave = os.openpty()
    try:
        with meshvision.Port(os.ttyname(slave)) as port:
            os.write(master, b"ready")
            with patch.object(os, "read", side_effect=BlockingIOError()):
                assert port.read() == b""
            assert port.read() == b"ready"
            with patch.object(os, "write", side_effect=[BlockingIOError(), 3, 8]) as write:
                port.send(b"x")
                assert write.call_args.args[1] == envelope(b"x")[3:]
            with patch.object(os, "write", side_effect=BlockingIOError()):
                try:
                    port.send(b"x", timeout=.005)
                except TimeoutError:
                    pass
                else:
                    raise AssertionError("write deadline ignored")
    finally:
        os.close(master)
        os.close(slave)


def run():
    transient_usb()
    status = meshvision.PreviewStatus()
    status.on_port("test")
    now = time.monotonic()
    status.gateway_seen = now
    status.cameras["020304050608"] = now
    status.diagnostic(b"DIAG 020304050608 11 0")
    status.diagnostic(b"DIAG 020304050608 99 0")
    assert status.message(now, None, 0)[0] == "未收到 SPI 数据"
    status.diagnostic(b"DIAG 020304050608 11 5")
    assert "阶段 5" in status.message(now, None, 0)[1]
    status.diagnostic(b"DIAG 020304050608 5 -1")
    assert "CSI" in status.message(now, "020304050608", 0)[0]
    status.on_port("other")
    assert not status.faults
    paths = []
    fds = []
    stop = threading.Event()
    waiting = threading.Event()
    received = []
    opened = {}
    by_path = {}
    gateway = b"STAT 020304050607 gateway 1 000000000000 0 10 0"
    camera = b"STAT 020304050608 camera 2 020304050607 -61 12 0"

    def attach():
        master, slave = os.openpty()
        tty.setraw(slave)
        fds.extend((master, slave))
        opened[master] = threading.Event()
        by_path[os.ttyname(slave)] = opened[master]
        paths.append(os.ttyname(slave))
        return master

    def changed(path):
        if not path:
            waiting.set()
        else:
            by_path[path].set()

    def capture():
        for _, packets, _ in meshvision.gateway(None, time.monotonic()+10, Counter(),
                                               stop, changed):
            received.extend(packets)

    def send(master, packet):
        assert opened[master].wait(3)
        os.write(master, envelope(packet))
        until = time.monotonic() + 2
        while (not received or received[-1] != packet) and time.monotonic() < until:
            time.sleep(.02)
        assert received[-1:] == [packet], received

    with patch.object(meshvision, "serial_candidates", lambda: paths.copy()):
        worker = threading.Thread(target=capture)
        worker.start()
        try:
            assert waiting.wait(1)
            master = attach()
            send(master, gateway)
            send(master, camera)
            paths.clear()
            os.close(master)
            fds.remove(master)
            other = attach()
            master = attach()
            assert opened[other].wait(3)
            os.write(other, envelope(gateway.replace(b"050607", b"050699")))
            send(master, gateway)
            send(master, camera)
            assert received == [gateway, camera] * 2
        finally:
            stop.set()
            worker.join(1)
            for fd in fds:
                os.close(fd)
        assert not worker.is_alive()


if __name__ == "__main__":
    run()
