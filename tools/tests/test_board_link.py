"""Host tool against a fake board on a TCP socket (pyserial's socket:// port)."""
import socket
import threading
import time

import pytest

from espedge import cli, protocol
from espedge.simulate import synth_dump


class FakeBoard:
    """Answers the UART console protocol. `mangle` edits a dump before it is sent."""

    def __init__(self, mangle=lambda t: t):
        self.mangle = mangle
        self.ip = "0.0.0.0"
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.port = f"socket://127.0.0.1:{self.srv.getsockname()[1]}"
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        c, _ = self.srv.accept()
        for line in c.makefile("r"):
            line = line.strip()
            if line == "SAVE":
                c.sendall(b"#SAVED ESP_OK, rebooting\r\n")
                time.sleep(0.3)
                self.ip = "192.168.1.50"
            elif line.startswith("RUN"):
                kv = dict(t.split("=", 1) for t in line.split()[1:])
                c.sendall(b"#ARMED\r\n")
                dump = synth_dump("C", kv["stress"], kv["id"], secs=int(kv["secs"]), seed=1)
                c.sendall(self.mangle(dump).encode())
            else:
                c.sendall(b"#OK\r\n")
            c.sendall(f"READY config=C ip={self.ip}\r\n".encode())


def _run(board, out, *extra):
    return cli.main(["run", "--port", board.port, "--out", str(out), "--stress", "S0", "--secs", "2",
                     "--pause", "0", "--repeats", "2", *extra])


def test_wifi_reports_the_ip_after_the_reboot(capsys):
    b = FakeBoard()
    assert cli.main(["wifi", "--port", b.port, "--ssid", "my ap", "--password", "x"]) == 0
    assert "192.168.1.50" in capsys.readouterr().out


def test_campaign_saves_every_row(tmp_path):
    _run(FakeBoard(), tmp_path)
    runs = protocol.load_runs(tmp_path)
    assert [len(r.table("rt")) for r in runs] == [2000, 2000]


def test_lost_rows_are_flagged(tmp_path, capsys):
    def drop(t):
        lines = t.splitlines(keepends=True)
        return "".join(lines[:-500] + lines[-400:])
    assert _run(FakeBoard(drop), tmp_path) == 1
    assert "capture lost data" in capsys.readouterr().out


def test_failed_run_does_not_stop_the_campaign(tmp_path, capsys):
    n = iter(range(9))
    b = FakeBoard(lambda t: "#ERROR no PSRAM for trace\r\n" if next(n) == 0 else t)
    assert _run(b, tmp_path) == 1
    assert "1 failed" in capsys.readouterr().out
    assert len(protocol.load_runs(tmp_path)) == 1


def test_flood_is_stopped_when_the_board_never_dumps():
    from espedge.link import BoardLink
    b = FakeBoard(lambda t: "")
    link = BoardLink(b.port)
    called = []
    with pytest.raises(TimeoutError):
        link.run("id=x stress=S2 secs=1", timeout=1.5, quiet_after=0.2, on_quiet=lambda: called.append(1))
    link.close()
    assert called == [1]
