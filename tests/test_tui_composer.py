import pytest
from textual.app import App

from sigbot.bot import COMMAND_VERBS
from sigbot.tui.commands import COMMANDS, complete
from sigbot.tui.composer import CommandMenu, Composer


class Host(App):
    def __init__(self):
        super().__init__()
        self.sent = []

    def compose(self):
        yield Composer(id="c")

    def on_composer_submitted(self, message):
        self.sent.append(message.text)
        message.composer.remember(message.text)
        message.composer.clear()


class MenuHost(Host):
    def compose(self):
        yield CommandMenu(id="menu")
        yield Composer(id="c")

    def on_mount(self):
        self.query_one(Composer).menu = self.query_one(CommandMenu)


@pytest.mark.asyncio
async def test_enter_sends_and_ctrl_j_starts_a_new_line():
    app = Host()
    async with app.run_test() as pilot:
        app.query_one(Composer).focus()
        await pilot.press("h", "i", "ctrl+j", "x", "enter")
        await pilot.pause()
        assert app.sent == ["hi\nx"] and app.query_one(Composer).text == ""


@pytest.mark.asyncio
async def test_up_and_down_walk_the_history_and_return_to_the_draft():
    app = Host()
    async with app.run_test() as pilot:
        c = app.query_one(Composer)
        c.sent = ["first", "second"]
        c.focus()
        await pilot.press("d", "up")
        assert c.text == "second"
        await pilot.press("up")
        assert c.text == "first"
        await pilot.press("down", "down")
        assert c.text == "d"


@pytest.mark.asyncio
async def test_escape_clears_and_an_empty_enter_sends_nothing():
    app = Host()
    async with app.run_test() as pilot:
        app.query_one(Composer).focus()
        await pilot.press("a", "escape", "enter")
        await pilot.pause()
        assert app.query_one(Composer).text == "" and app.sent == []


def test_the_menu_knows_exactly_the_commands_the_bot_answers():
    assert {verb for verb, _ in COMMANDS} == set(COMMAND_VERBS) | {"/help", "/version"}


def test_completion_filters_by_prefix():
    assert [verb for verb, _ in complete("/mo")] == ["/model"]
    assert complete("hello") == [] and complete("/model 2") == []


@pytest.mark.asyncio
async def test_tab_completes_the_highlighted_command_and_enter_does_not_send_a_fragment():
    app = MenuHost()
    async with app.run_test() as pilot:
        app.query_one(Composer).focus()
        await pilot.press("/", "m", "o")
        await pilot.pause()
        assert app.query_one(CommandMenu).display
        await pilot.press("tab")
        assert app.query_one(Composer).text == "/model " and not app.query_one(CommandMenu).display
        await pilot.press("enter")
        await pilot.pause()
        assert app.sent == ["/model"]


@pytest.mark.asyncio
async def test_up_and_down_choose_in_the_menu_and_escape_closes_it_first():
    app = MenuHost()
    async with app.run_test() as pilot:
        box, menu = app.query_one(Composer), app.query_one(CommandMenu)
        box.focus()
        await pilot.press("/")
        await pilot.pause()
        first = menu.chosen()
        await pilot.press("down")
        assert menu.chosen() != first and box.text == "/"
        await pilot.press("escape")
        await pilot.pause()
        assert not menu.display and box.text == "/"


@pytest.mark.asyncio
async def test_walking_history_onto_a_command_does_not_open_the_menu():
    app = MenuHost()
    async with app.run_test() as pilot:
        box = app.query_one(Composer)
        box.sent = ["first", "/help"]
        box.focus()
        await pilot.press("up")
        await pilot.pause()
        assert box.text == "/help" and not app.query_one(CommandMenu).display
        await pilot.press("up")
        assert box.text == "first"
