"""What each tab looks like, at the Pi screenshot's size and at 80×24. A change here is reviewed as a
picture (scripts/console_shots.py) before --snapshot-update accepts it."""
import pytest

from tests.tui_scenarios import console_scenario

SIZES = [(116, 28), (80, 24)]


@pytest.mark.parametrize("size", SIZES, ids=lambda s: f"{s[0]}x{s[1]}")
@pytest.mark.parametrize("tab", ["chat", "setup", "settings"])
def test_console_tab_looks_right(snap_compare, tab, size):
    assert snap_compare(console_scenario(tab), terminal_size=size)


def test_chat_without_a_bot_looks_right(snap_compare):
    assert snap_compare(console_scenario("chat", bot_running=False), terminal_size=(116, 28))
