import pytest
from textual.app import App
from textual.widgets import Static

from sigbot.tui.messages import ItemView, Transcript, signal_content
from sigbot.tui.transcript import Item, Step


class Host(App):
    def __init__(self):
        super().__init__(ansi_color=True)
        self.theme = "ansi-dark"

    def compose(self):
        yield Transcript(id="t")


def texts(widget) -> str:
    return "\n".join(str(s.content) for s in widget.query(Static) if s.display)


def test_a_reply_shows_signal_styles_not_markers():
    content = signal_content("Friday **dentist** and `code`")
    assert content.plain == "Friday dentist and code"
    assert [(s.start, s.end, s.style) for s in content.spans] == [(7, 14, "bold"), (19, 23, "$secondary")]


@pytest.mark.asyncio
async def test_work_rows_follow_the_trace_mode_and_expand_on_their_own():
    app = Host()
    async with app.run_test() as pilot:
        t = app.query_one(Transcript)
        work = Item("w:1", "work", steps=(Step("tool", "search", "q=1 · 0.4s"), Step("result", "a\nb\nc")),
                    meta="0.4s")
        await t.sync([Item("u:1", "user", "hi", "14:00"), work], "compact")
        await pilot.pause()
        view = t.views()["w:1"]
        assert "… +1 lines" in texts(view) and "c" not in texts(view).splitlines()
        view.toggle()
        await pilot.pause()
        assert "c" in texts(view).splitlines()
        await t.sync([Item("u:1", "user", "hi", "14:00"), work], "hidden")
        await pilot.pause()
        assert view.display is False


@pytest.mark.asyncio
async def test_the_busy_row_counts_seconds_from_the_clock():
    app = Host()
    async with app.run_test() as pilot:
        t = app.query_one(Transcript)
        t.clock = lambda: 12_400
        await t.sync([Item("busy:1", "busy", "sigbot is working", since_ms=10_000)], "compact")
        await pilot.pause()
        assert "sigbot is working · 2s" in texts(t)


@pytest.mark.asyncio
async def test_sync_keeps_widgets_for_kept_keys_and_mounts_new_ones_in_order():
    app = Host()
    async with app.run_test() as pilot:
        t = app.query_one(Transcript)
        await t.sync([Item("u:1", "user", "hello"), Item("q:2", "queued", "next")], "compact")
        first = t.views()["u:1"]
        await t.sync([Item("u:1", "user", "hello"), Item("u:2", "user", "next"), Item("b:3", "bot", "hi")], "compact")
        await pilot.pause()
        assert [v.item.key for v in t.query_children(ItemView)] == ["u:1", "u:2", "b:3"]
        assert t.views()["u:1"] is first


@pytest.mark.asyncio
async def test_a_kept_item_that_changes_kind_or_place_is_restyled_and_moved():
    app = Host()
    async with app.run_test() as pilot:
        t = app.query_one(Transcript)
        await t.sync([Item("u:1", "user", "q"), Item("q:2", "queued", "x"), Item("w:9", "work")], "compact")
        await t.sync([Item("u:1", "user", "q"), Item("w:9", "work"), Item("q:2", "stale", "x")], "compact")
        await pilot.pause()
        assert [v.item.key for v in t.query_children(ItemView)] == ["u:1", "w:9", "q:2"]
        stale = t.views()["q:2"]
        assert stale.has_class("stale") and not stale.has_class("queued")


@pytest.mark.asyncio
async def test_new_items_follow_the_bottom_but_never_pull_a_reader_back_down():
    app = Host()
    async with app.run_test(size=(60, 10)) as pilot:
        t = app.query_one(Transcript)
        items = [Item(f"b:{n}", "bot", f"line {n}") for n in range(30)]
        await t.sync(items, "compact")
        await pilot.pause(0.2)
        assert t.scroll_y == t.max_scroll_y > 0
        t.scroll_home(animate=False)
        await pilot.pause()
        await t.sync(items + [Item("b:99", "bot", "new")], "compact")
        await pilot.pause(0.2)
        assert t.scroll_y == 0 and t.has_new_below()
        t.scroll_end(animate=False)
        await pilot.pause()
        await t.sync(items + [Item("b:99", "bot", "new"), Item("b:100", "bot", "newer")], "compact")
        await pilot.pause(0.2)
        assert t.scroll_y == t.max_scroll_y and not t.has_new_below()


@pytest.mark.asyncio
async def test_the_busy_row_follows_the_step_that_runs_now():
    app = Host()
    async with app.run_test() as pilot:
        t = app.query_one(Transcript)
        t.clock = lambda: 12_400
        await t.sync([Item("busy:1", "busy", "sigbot is working", since_ms=10_000)], "compact")
        await pilot.pause()
        await t.sync([Item("p:1", "work", steps=(Step("tool", "search_history", 'query="friday"'),)),
                      Item("busy:1", "busy", "sigbot is running search_history", since_ms=10_000)], "compact")
        await pilot.pause(0.2)
        assert "sigbot is running search_history · 2s" in texts(t) and "search_history" in texts(t.views()["p:1"])
