import asyncio

from sigbot import main
from sigbot.heartbeat import Heartbeat


def test_write_throttled_and_atomic(tmp_path):
    now = [1000.0]
    hb = Heartbeat(tmp_path / "hb", min_interval=60, clock=lambda: now[0])
    hb.write()
    assert (tmp_path / "hb").read_text() == "1000"
    assert not (tmp_path / "hb.tmp").exists()  # renamed, not left behind

    now[0] += 30  # inside the throttle window: no rewrite
    hb.write()
    assert (tmp_path / "hb").read_text() == "1000"

    now[0] += 31  # window passed
    hb.write()
    assert (tmp_path / "hb").read_text() == "1061"


def test_beat_now_forces_a_write(tmp_path):
    now = [1000.0]
    hb = Heartbeat(tmp_path / "hb", min_interval=60, clock=lambda: now[0])
    hb.write()
    now[0] += 5
    hb.beat_now()  # startup writes even inside the throttle window
    assert (tmp_path / "hb").read_text() == "1005"


def test_write_never_raises(tmp_path):
    hb = Heartbeat(tmp_path / "missing-parent" / "x" / "hb", clock=lambda: 1.0)
    (tmp_path / "missing-parent").write_text("a file, not a dir")  # mkdir will fail
    hb.write()  # OSError is swallowed: the pump must never break over a heartbeat


async def test_pump_updates_the_heartbeat(store, tmp_path):
    class Source:
        async def receive(self):
            yield {"envelope": {"dataMessage": {"message": "hi", "timestamp": 1}}}

    class Router:
        async def on_event(self, msg):
            pass

    now = [1000.0]
    hb = Heartbeat(tmp_path / "hb", clock=lambda: now[0])
    await main.pump(Source(), Router(), heartbeat=hb)
    assert (tmp_path / "hb").exists()
