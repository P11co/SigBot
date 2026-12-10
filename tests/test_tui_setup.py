"""The Setup tab driven headlessly: a first-timer's path from an empty folder to a set-up bot,
against a stand-in for the Signal bridge."""
import io

import pytest
from PIL import Image
from textual.widgets import Input, OptionList, SelectionList, Static

from sigbot.checks import Catalogue
from sigbot.config import REQUIRED, load_config
from sigbot.onboarding import Account, saved_endpoint, saved_identity, saved_timezone
from sigbot.signal_account import BridgeError
from sigbot.tui.app import ConsoleApp, run_console
from sigbot.tui.setup import model_detail, model_label, model_sort_key

from tests.test_signal_account import picture, sample_code


class FakeBridge:
    """The bridge's account calls, with state a test can arrange and inspect."""

    def __init__(self, accounts=(), people=(), groups=(), uuid="uuid-bot"):
        self.held = list(accounts)
        self.seen_people = list(people)
        self.in_groups = list(groups)
        self.uuid = uuid
        self.calls = []
        self.fail = {}      # method name -> message of the BridgeError it raises
        self.linking = ""   # the number that appears once a link QR has been asked for and polled

    def _call(self, name, *args):
        self.calls.append((name, *args))
        if name in self.fail:
            raise BridgeError(self.fail[name])

    async def accounts(self):
        self._call("accounts")
        if self.linking and ("link_qr",) in [call[:1] for call in self.calls]:
            self.held.append(Account(self.linking, "uuid-linked"))
            self.linking = ""
        return list(self.held)

    async def register(self, number, captcha, voice=False):
        self._call("register", number, captcha, voice)

    async def verify(self, number, code):
        self._call("verify", number, code)
        self.held.append(Account(number, ""))

    async def set_profile_name(self, number, name):
        self._call("set_profile_name", number, name)

    async def account_uuid(self, number):
        self._call("account_uuid", number)
        return next((a.uuid for a in self.held if a.number == number and a.uuid), self.uuid)

    async def link_qr(self, device_name):
        self._call("link_qr", device_name)
        return picture(sample_code())

    async def people(self, number):
        self._call("people", number)
        return list(self.seen_people)

    async def groups(self, number):
        self._call("groups", number)
        return list(self.in_groups)


ALICE = {"uuid": "uuid-alice", "number": "+15555550101", "name": "Alice"}
BOB = {"uuid": "uuid-bob", "number": "", "name": "Bob"}


async def offline_model_catalogue(base_url, api_key):
    """The default test seam: opening the reply-model screen must never use the real network."""
    return Catalogue(base_url, None, "offline test endpoint")


def catalogue_loader(models, calls=None):
    """A catalogue loader returning `models` and recording the endpoint/key it was asked with."""
    async def load(base_url, api_key):
        if calls is not None:
            calls.append((base_url, api_key))
        return Catalogue(base_url, models)
    return load


def catalog_model(model, *, tools=True, images=True, free=True, name="", context=100000):
    raw = {"id": model, "name": name, "context_length": context}
    if tools is not None:
        raw["supported_parameters"] = ["tools"] if tools else []
    if images is not None:
        raw["architecture"] = {"input_modalities": ["text", *(["image"] if images else [])]}
    if free is not None:
        raw["pricing"] = {"prompt": "0" if free else "0.000001", "completion": "0" if free else "0.000001"}
    return raw


def test_model_picker_labels_and_sorts_facts_without_calling_unknown_bad():
    catalogue = Catalogue("http://llm", {
        "unknown/caps": {"id": "unknown/caps"},
        "paid/vision": catalog_model("paid/vision", free=False),
        "free/text": catalog_model("free/text", images=False),
        "free/vision": catalog_model("free/vision"),
        "broken/no-tools": catalog_model("broken/no-tools", tools=False),
    })
    entries = sorted(catalogue.entries(), key=model_sort_key)
    assert [entry.id for entry in entries] == [
        "free/vision", "paid/vision", "unknown/caps", "free/text", "broken/no-tools"]
    assert "free text" in model_label(entries[0]) and "sees images" in model_label(entries[0])
    assert "paid" in model_label(entries[1])
    assert "tools?" in model_label(entries[2]) and "images?" in model_label(entries[2])
    assert "text only" in model_label(entries[3])
    assert "no tools" in model_label(entries[4])
    assert "photos need a separate vision model" in model_detail(entries[3])
    assert "tools will not work" in model_detail(entries[4])


def first_timer(tmp_path, yaml="timezone: UTC\nmodel: m/x\n", env=None, bridge=None,
                model_catalogue_loader=offline_model_catalogue):
    """The console as a new install opens it: example-like config, a model key, no database."""
    path = tmp_path / "config.yaml"
    path.write_text(yaml + f"db_path: {tmp_path / 'sigbot.db'}\npersona_path: {tmp_path / 'none.md'}\n")
    base = {"SIGNAL_API_URL": "http://signal", "LLM_BASE_URL": "http://llm/v1", "LLM_API_KEY": "key"}
    cfg = load_config(path, base if env is None else env, optional=REQUIRED)
    bridge = bridge if bridge is not None else FakeBridge()
    return ConsoleApp(cfg, initial_tab="setup", bridge=bridge,
                      model_catalogue_loader=model_catalogue_loader), bridge


def table_rows(app):
    tab = app.setup_tab()
    return {step.key: (step.state, step.summary) for step in tab.steps}


def text_of(widget):
    return str(widget.content)


async def settle(pilot):
    await pilot.app.workers.wait_for_complete()
    await pilot.pause()


async def press_on(pilot, key_of_step):
    """Move the cursor to one step and press Enter on it."""
    tab = pilot.app.setup_tab()
    tab.query_one("#setup-table").move_cursor(row=[step.key for step in tab.steps].index(key_of_step))
    await pilot.pause()
    await pilot.press("enter")
    await settle(pilot)


async def test_whole_first_run_by_registering_a_number(tmp_path):
    app, bridge = first_timer(tmp_path, bridge=FakeBridge(people=[ALICE, BOB],
                                                          groups=[{"internal_id": "G==", "name": "Friends", "members": 3}]))
    async with app.run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        tab = app.setup_tab()
        assert app.active_tab() == "setup" and app.focused.id == "setup-table"
        assert "Setup · 3 of 7 done · next: Database" in text_of(tab.query_one("#setup-summary", Static))
        assert tab.selected().key == "database"          # the cursor starts on the first open step
        assert "Press Enter to create it now" in text_of(tab.query_one("#setup-detail", Static))

        await pilot.press("enter")                        # 1. database
        await settle(pilot)
        assert (tmp_path / "sigbot.db").is_file()
        assert table_rows(app)["reply_model"] == ("done", "m/x (unchecked)")
        assert tab.selected().key == "account"            # bridge is up, so the account is next

        await pilot.press("enter")                        # 6. account → register
        await settle(pilot)
        screen = app.screen
        assert type(screen).__name__ == "AccountScreen"
        choices = screen.query_one("#account-choices", OptionList)
        assert [choices.get_option_at_index(i).id for i in range(choices.option_count)] == ["register", "link"]
        await pilot.press("enter")
        await pilot.press(*"15555550100", "enter")         # not international format: refused
        assert "international format" in text_of(screen.query_one("#account-note", Static))
        screen.query_one("#account-input", Input).value = "+15555550100"
        await pilot.press("enter")
        assert "signalcaptchas.org" in text_of(screen.query_one("#account-help", Static))
        screen.query_one("#account-input", Input).value = "https://example.org/not-it"
        await pilot.press("enter")
        assert "not the captcha link" in text_of(screen.query_one("#account-note", Static))
        screen.query_one("#account-input", Input).value = "signalcaptcha://token"
        await pilot.press("enter")
        await settle(pilot)
        assert ("register", "+15555550100", "signalcaptcha://token", False) in bridge.calls
        assert "six-digit code" in text_of(screen.query_one("#account-help", Static))
        await pilot.press(*"123-456", "enter")
        await settle(pilot)
        assert ("verify", "+15555550100", "123456") in bridge.calls
        assert ("set_profile_name", "+15555550100", "sigbot") in bridge.calls
        assert type(app.screen).__name__ != "AccountScreen"
        assert saved_identity(app.store_obj) == ("+15555550100", "uuid-bot")
        assert (app.cfg.bot_number, app.cfg.bot_uuid) == ("+15555550100", "uuid-bot")
        assert table_rows(app)["account"] == ("done", "+15555550100 (saved by setup)")
        assert tab.selected().key == "operator"

        await pilot.press("enter")                        # 7. operator → pick Alice
        await settle(pilot)
        screen = app.screen
        people = screen.query_one("#operator-people", OptionList)
        assert [people.get_option_at_index(i).prompt for i in range(people.option_count)] == ["Alice · +15555550101", "Bob"]
        await pilot.press("enter")
        await settle(pilot)
        assert app.settings_obj.get("operator") == "uuid-alice"
        assert app.settings_obj.get("dm_allowlist") == ["uuid-alice"]
        assert app.store_obj.number_for("uuid-alice") == "+15555550101"
        assert table_rows(app)["operator"] == ("done", "Alice")
        summary = text_of(tab.query_one("#setup-summary", Static))
        assert summary.startswith("Setup · all 7 done") and "python -m sigbot" in summary

        await press_on(pilot, "groups")                   # 8. groups (optional)
        screen = app.screen
        assert type(screen).__name__ == "GroupsScreen"
        await pilot.press("space", "ctrl+s")
        await settle(pilot)
        assert app.settings_obj.get("group_ids") == ["G=="]
        assert table_rows(app)["groups"] == ("done", "1 group")

        await pilot.press("f4")                           # the chat is now linked to the operator
        await pilot.pause()
        assert app.focused.id == "chat-input" and app.chat_tab().chat_key == "uuid-alice"


async def test_linking_shows_a_qr_code_and_finishes_when_the_account_appears(tmp_path):
    bridge = FakeBridge()
    bridge.linking = "+15555550177"
    app, _ = first_timer(tmp_path, bridge=bridge)
    async with app.run_test(size=(120, 50)) as pilot:
        await settle(pilot)
        await pilot.press("enter")                        # database
        await settle(pilot)
        await pilot.press("enter")                        # account
        await settle(pilot)
        screen = app.screen
        await pilot.press("down", "enter")                # "Link to an existing Signal account"
        await settle(pilot)
        assert ("link_qr", "sigbot") in bridge.calls
        qr = screen.query_one("#account-qr", Static).content
        assert str(qr).count("▀") == 29 * 15              # 25 modules + a border of 2, two rows per line
        assert "Linked devices" in text_of(screen.query_one("#account-help", Static))
        await pilot.pause(2.3)                            # the poll finds the new account
        await settle(pilot)
        assert type(app.screen).__name__ != "AccountScreen"
        assert saved_identity(app.store_obj) == ("+15555550177", "uuid-linked")
        assert ("set_profile_name", "+15555550177", "sigbot") not in bridge.calls  # never renames a person's account


async def test_account_already_on_the_bridge_is_offered_first(tmp_path):
    app, bridge = first_timer(tmp_path, bridge=FakeBridge(accounts=[Account("+15555550100", "uuid-held")]))
    async with app.run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        await pilot.press("enter")
        await settle(pilot)
        await pilot.press("enter")
        await settle(pilot)
        choices = app.screen.query_one("#account-choices", OptionList)
        assert choices.get_option_at_index(0).id == "use:+15555550100"
        await pilot.press("enter")
        await settle(pilot)
        assert saved_identity(app.store_obj) == ("+15555550100", "uuid-held")


async def test_registration_failures_stay_on_the_step_with_signals_reason(tmp_path):
    bridge = FakeBridge(uuid="")
    bridge.fail["register"] = "Invalid captcha given"
    app, _ = first_timer(tmp_path, bridge=bridge)
    async with app.run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        await pilot.press("enter")
        await settle(pilot)
        await pilot.press("enter")
        await settle(pilot)
        screen = app.screen
        await pilot.press("enter")
        screen.query_one("#account-input", Input).value = "+15555550100"
        await pilot.press("enter")
        screen.query_one("#account-input", Input).value = "signalcaptcha://stale"
        await pilot.press("enter")
        await settle(pilot)
        assert screen.stage == "captcha"
        assert "Invalid captcha given" in text_of(screen.query_one("#account-note", Static))
        del bridge.fail["register"]
        bridge.fail["verify"] = "Verify error: wrong code"
        screen.query_one("#account-input", Input).value = "signalcaptcha://fresh"
        await pilot.press("enter")
        await settle(pilot)
        await pilot.press(*"000000", "enter")
        await settle(pilot)
        assert screen.stage == "code" and "wrong code" in text_of(screen.query_one("#account-note", Static))
        del bridge.fail["verify"]
        await pilot.press(*"123456", "enter")
        await settle(pilot)
        assert screen.stage == "uuid"                     # the bridge reports no id: ask for it
        assert saved_identity(app.store_obj) == ("", "")
        await pilot.press(*"uuid-pasted", "enter")
        await settle(pilot)
        assert saved_identity(app.store_obj) == ("+15555550100", "uuid-pasted")
        await pilot.press("enter")                        # operator: nobody seen, bridge then fails
        await settle(pilot)
        screen = app.screen
        assert "has not seen anyone yet" in text_of(screen.query_one("#operator-note", Static))
        assert app.focused.id == "operator-input"
        bridge.fail["people"] = "timeout"
        await pilot.press("ctrl+r")
        await settle(pilot)
        assert "Could not ask the bridge: timeout" in text_of(screen.query_one("#operator-note", Static))
        await pilot.press(*"uuid-me", "enter")
        await settle(pilot)
        assert app.settings_obj.get("operator") == "uuid-me" and app.settings_obj.get("dm_allowlist") == ["uuid-me"]
        await pilot.press("escape")


async def test_nothing_in_the_files_is_all_settled_in_the_tab(tmp_path):
    """The two copied example files with nothing edited: the endpoint, its key and the timezone
    are typed into the checklist, and saved for the bot to start with."""
    app, bridge = first_timer(tmp_path, yaml="model: m/x\n", env={"SIGNAL_API_URL": "http://signal"})
    async with app.run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        tab = app.setup_tab()
        status = lambda: text_of(tab.query_one("#setup-status", Static))
        assert tab.selected().key == "database"
        assert table_rows(app)["model_key"] == ("waiting", "needs the database")
        await press_on(pilot, "model_key")
        assert "do the earlier steps first" in status() and type(app.screen).__name__ == "Screen"

        await press_on(pilot, "database")
        assert tab.selected().key == "model_key"            # the next open step
        assert "Press Enter to type the endpoint and paste its key" in text_of(tab.query_one("#setup-detail", Static))

        await pilot.press("enter")                          # 2. model key: the endpoint first
        await settle(pilot)
        entry = app.screen.query_one("#prompt-input", Input)
        assert entry.value == "https://openrouter.ai/api/v1" and not entry.password
        entry.value = "not a url"
        await pilot.press("enter")
        assert "not a URL" in text_of(app.screen.query_one("#prompt-note", Static))
        entry.value = "https://models.example/v1"
        await pilot.press("enter")
        await settle(pilot)
        entry = app.screen.query_one("#prompt-input", Input)
        assert entry.password and "models.example" in text_of(app.screen.query_one(".dialog-help", Static))
        assert saved_endpoint(app.store_obj) == ("", "")     # nothing saved before the key is given
        await pilot.press("enter")                          # an empty key is not saved either
        assert type(app.screen).__name__ == "PromptScreen"
        await pilot.press(*"sk-typed-key", "enter")
        await settle(pilot)
        assert saved_endpoint(app.store_obj) == ("https://models.example/v1", "sk-typed-key")
        assert (app.cfg.llm_base_url, app.cfg.llm_api_key) == ("https://models.example/v1", "sk-typed-key")
        assert table_rows(app)["model_key"] == ("done", "key for models.example (saved by setup)")
        assert "check that the reply model is one it serves" in status()
        assert tab.selected().key == "timezone"

        await pilot.press("enter")                          # 3. timezone
        await settle(pilot)
        assert type(app.screen).__name__ == "TimezoneScreen"
        await pilot.press(*"Mars/Olympus")
        await pilot.pause()
        assert "No matching timezone" in text_of(app.screen.query_one("#timezone-note", Static))
        entry = app.screen.query_one("#timezone-filter", Input)
        entry.value = ""
        await pilot.pause()
        await pilot.press(*"berlin")
        await pilot.pause()
        await pilot.press("enter")                          # one match: Enter accepts it from the filter
        await settle(pilot)
        assert saved_timezone(app.store_obj) == "Europe/Berlin" and app.cfg.timezone == "Europe/Berlin"
        assert table_rows(app)["timezone"] == ("done", "Europe/Berlin (saved by setup)")
        assert tab.selected().key == "account"              # model m/x was seeded, the bridge is up

        await press_on(pilot, "model_key")                  # a saved key can be replaced in place
        assert app.screen.query_one("#prompt-input", Input).value == "https://models.example/v1"
        await pilot.press("escape")
        await settle(pilot)
        assert saved_endpoint(app.store_obj) == ("https://models.example/v1", "sk-typed-key")
    assert "sk-typed-key" not in "".join(str(call) for call in bridge.calls)

    # the bot, started afterwards, reads all three back
    from sigbot.onboarding import adopt_saved
    from sigbot.store import Store

    cfg = load_config(tmp_path / "config.yaml", {"SIGNAL_API_URL": "http://signal"}, optional=REQUIRED)
    adopt_saved(cfg, Store(cfg.db_path))
    assert (cfg.llm_base_url, cfg.llm_api_key, cfg.timezone) == ("https://models.example/v1", "sk-typed-key", "Europe/Berlin")


async def test_timezone_can_be_chosen_from_the_list_after_a_country_filter(tmp_path):
    app, _ = first_timer(tmp_path, yaml="model: m/x\n")
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(pilot)
        await press_on(pilot, "database")
        await press_on(pilot, "timezone")
        assert type(app.screen).__name__ == "TimezoneScreen"
        assert app.screen.query_one("#timezone-list", OptionList).outer_size.height >= 8
        assert app.screen.query_one("#timezone-list", OptionList).region.bottom <= 24
        await pilot.press(*"korea")
        await pilot.pause()
        zones = app.screen.query_one("#timezone-list", OptionList)
        ids = [option.id for option in zones.options]
        assert "Asia/Pyongyang" in ids and "Asia/Seoul" in ids
        await pilot.press("down")                           # leave the filter for the visible list
        target = ids.index("Asia/Seoul")
        while zones.highlighted < target:
            await pilot.press("down")
        await pilot.press("enter")
        await settle(pilot)
        assert saved_timezone(app.store_obj) == "Asia/Seoul"
        assert table_rows(app)["timezone"] == ("done", "Asia/Seoul (saved by setup)")


async def test_reply_model_can_be_chosen_from_the_live_catalogue_after_a_filter(tmp_path):
    calls = []
    gemma = "google/gemma-4-31b-it:free"
    models = {
        "paid/text-only": catalog_model("paid/text-only", images=False, free=False),
        gemma: catalog_model(gemma, name="Google: Gemma 4 31B (free)", context=262144),
        "plain/unknown": {"id": "plain/unknown"},
    }
    yaml = ('providers:\n  nim: {base_url: "https://integrate.api.nvidia.com/v1", key_env: NVIDIA_API_KEY}\n'
            f"models:\n  - old/stale\n  - nim/nvidia/valid\n  - {gemma}\n")
    app, _ = first_timer(tmp_path, yaml=yaml, model_catalogue_loader=catalogue_loader(models, calls))
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(pilot)
        await press_on(pilot, "database")
        assert table_rows(app)["reply_model"] == ("todo", "none chosen")
        await press_on(pilot, "reply_model")
        assert type(app.screen).__name__ == "ModelScreen"
        assert calls == [("http://llm/v1", "key")]
        screen = app.screen
        assert screen.query_one("ModelScreen > Vertical").outer_size.height <= 24
        assert "tool calling: yes" in text_of(screen.query_one("#model-detail", Static))
        assert "cost of ordinary text: free" in text_of(screen.query_one("#model-detail", Static))
        options = screen.query_one("#model-list", OptionList)
        assert options.get_option_at_index(1).id == gemma       # suitable free models sort first
        await pilot.press(*"gemma")
        await pilot.pause()
        assert [option.id for option in options.options] == ["__sigbot_type_model_id__", gemma]
        await pilot.press("enter")                              # one match: Enter accepts it from the filter
        await settle(pilot)
        assert app.settings_obj.get("model") == gemma
        assert app.settings_obj.get("models") == [gemma, "nim/nvidia/valid"]  # stale dropped, provider kept
        assert table_rows(app)["reply_model"] == ("done", gemma)
        status = text_of(app.setup_tab().query_one("#setup-status", Static))
        assert "removed from /model" in status and "old/stale" in status


async def test_a_saved_reply_model_missing_from_the_live_catalogue_becomes_a_setup_step_again(tmp_path):
    calls = []
    models = {"new/vision": catalog_model("new/vision")}
    app, _ = first_timer(tmp_path, yaml="timezone: UTC\nmodel: old/stale\n",
                         model_catalogue_loader=catalogue_loader(models, calls))
    async with app.run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        await press_on(pilot, "database")
        await settle(pilot)
        assert calls == [("http://llm/v1", "key")]
        assert table_rows(app)["reply_model"] == ("todo", "not served by the endpoint")
        assert app.setup_tab().selected().key == "reply_model"  # a blocking discovery gets the cursor
        assert "next: Reply model" in text_of(app.setup_tab().query_one("#setup-summary", Static))
        step = next(step for step in app.setup_tab().steps if step.key == "reply_model")
        assert "retired or renamed" in step.how and "old/stale" in step.how


async def test_model_catalogue_failure_keeps_existing_offerings_and_allows_a_manual_id(tmp_path):
    async def refused(base_url, api_key):
        return Catalogue(base_url, None, "Client error '401 Unauthorized' for url")

    app, _ = first_timer(tmp_path, yaml="models:\n  - old/existing\n", model_catalogue_loader=refused)
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(pilot)
        await press_on(pilot, "database")
        await press_on(pilot, "reply_model")
        screen = app.screen
        assert type(screen).__name__ == "ModelScreen"
        assert "refused the key" in text_of(screen.query_one("#model-note", Static))
        assert app.focused.id == "model-list"                  # filtering is useless without entries
        await pilot.press("enter")                             # Type a model id yourself instead
        await settle(pilot)
        assert type(app.screen).__name__ == "PromptScreen"
        await pilot.press(*"local/custom-model", "enter")
        await settle(pilot)
        assert app.settings_obj.get("model") == "local/custom-model"
        assert app.settings_obj.get("models") == ["local/custom-model", "old/existing"]


async def test_a_manual_model_missing_from_the_catalogue_warns_without_blocking_setup(tmp_path):
    models = {"listed/vision": catalog_model("listed/vision")}
    app, _ = first_timer(tmp_path, yaml="timezone: UTC\n",
                         model_catalogue_loader=catalogue_loader(models))
    async with app.run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        await press_on(pilot, "database")
        await press_on(pilot, "reply_model")
        screen = app.screen
        assert type(screen).__name__ == "ModelScreen"
        choices = screen.query_one("#model-list", OptionList)
        choices.highlighted = 0  # Type a model id yourself instead
        choices.focus()
        await pilot.pause()
        await pilot.press("enter")
        await settle(pilot)
        await pilot.press(*"local/unlisted", "enter")
        await settle(pilot)
        assert app.settings_obj.get("model") == "local/unlisted"
        assert table_rows(app)["reply_model"] == ("done", "local/unlisted (not in catalog)")
        step = next(step for step in app.setup_tab().steps if step.key == "reply_model")
        assert "You confirmed local/unlisted yourself" in step.how


async def test_endpoint_in_env_means_only_its_key_is_asked_for(tmp_path):
    env = {"SIGNAL_API_URL": "http://signal", "LLM_BASE_URL": "https://a.example/v1"}
    app, _ = first_timer(tmp_path, env=env)
    async with app.run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        await press_on(pilot, "database")
        assert table_rows(app)["model_key"] == ("todo", "no key for a.example")
        await press_on(pilot, "model_key")
        entry = app.screen.query_one("#prompt-input", Input)
        assert entry.password and "a.example" in text_of(app.screen.query_one(".dialog-help", Static))
        await pilot.press(*"sk-a", "enter")
        await settle(pilot)
        assert saved_endpoint(app.store_obj) == ("https://a.example/v1", "sk-a") and app.cfg.llm_api_key == "sk-a"
        assert table_rows(app)["model_key"] == ("done", "key for a.example (saved by setup)")


async def test_steps_set_in_files_and_steps_that_wait_explain_themselves(tmp_path):
    app, bridge = first_timer(tmp_path, yaml="timezone: Mars/Olympus\n")
    async with app.run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        tab = app.setup_tab()
        assert bridge.calls == [("accounts",)]             # an injected bridge is still asked
        assert tab.selected().key == "database"
        await press_on(pilot, "model_key")                 # done, from .env: changed there, not here
        assert "set in a file" in text_of(tab.query_one("#setup-status", Static))
        assert "LLM_BASE_URL" in text_of(tab.query_one("#setup-detail", Static))
        await press_on(pilot, "timezone")                  # a bad name in config.yaml is fixed there
        assert "set in a file" in text_of(tab.query_one("#setup-status", Static))
        assert type(app.screen).__name__ == "Screen"
        assert not (tmp_path / "sigbot.db").exists()
        await press_on(pilot, "operator")
        assert "do the earlier steps first" in text_of(tab.query_one("#setup-status", Static))
        assert type(app.screen).__name__ == "Screen"
        await press_on(pilot, "reply_model")
        assert type(app.screen).__name__ == "Screen"       # waits on the database
        await press_on(pilot, "database")
        assert (tmp_path / "sigbot.db").is_file()
        assert tab.selected().key == "timezone"            # still the first open step
        await press_on(pilot, "reply_model")
        assert type(app.screen).__name__ == "ModelScreen"
        assert "Could not read the model list" in text_of(app.screen.query_one("#model-note", Static))
        await pilot.press("enter")                         # the only entry is the manual fallback
        await settle(pilot)
        assert type(app.screen).__name__ == "PromptScreen"
        await pilot.press(*"vendor/model-a", "enter")
        await settle(pilot)
        assert app.settings_obj.get("model") == "vendor/model-a"
        assert table_rows(app)["reply_model"] == ("done", "vendor/model-a (unchecked)")


async def test_bridge_that_is_down_is_named_and_can_be_looked_at_again(tmp_path):
    bridge = FakeBridge()
    bridge.fail["accounts"] = "All connection attempts failed"
    app, _ = first_timer(tmp_path, bridge=bridge)
    async with app.run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        await pilot.press("enter")                        # database
        await settle(pilot)
        tab = app.setup_tab()
        assert table_rows(app)["bridge"] == ("todo", "not reachable: All connection attempts failed")
        assert table_rows(app)["account"] == ("waiting", "needs the Signal bridge")
        assert tab.selected().key == "bridge"
        assert "docker compose up -d signal-api" in text_of(tab.query_one("#setup-detail", Static))
        del bridge.fail["accounts"]
        await pilot.press("r")
        await settle(pilot)
        assert table_rows(app)["bridge"][0] == "done" and table_rows(app)["account"][0] == "todo"


async def test_no_bridge_address_means_no_bridge_calls(tmp_path):
    env = {"LLM_BASE_URL": "http://llm/v1", "LLM_API_KEY": "key"}
    path = tmp_path / "config.yaml"
    path.write_text(f"timezone: UTC\ndb_path: {tmp_path / 'sigbot.db'}\n")
    app = ConsoleApp(load_config(path, env, optional=REQUIRED), initial_tab="setup")
    async with app.run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        assert app.bridge is None
        assert table_rows(app)["bridge"] == ("todo", "no SIGNAL_API_URL in .env")


async def test_setup_tab_keys_and_footer(tmp_path):
    from tests.test_tui import offered

    app, _ = first_timer(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        assert offered(app) == {"show_tab", "toggle_logs", "help", "copy_or_quit"}
        assert not app.check_action("show_tab", ("setup",)) and app.check_action("show_tab", ("settings",))
        await pilot.press("f3")
        await pilot.pause()
        assert app.active_tab() == "settings"
        await pilot.press("3")
        await pilot.pause()
        assert app.active_tab() == "chat"
        await pilot.press("f2")
        await pilot.pause()
        assert app.active_tab() == "setup" and app.focused.id == "setup-table"


def test_console_opens_on_setup_until_setup_is_finished(tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(ConsoleApp, "run", lambda self: opened.append(self.initial_tab))
    path = tmp_path / "config.yaml"
    path.write_text(f"timezone: UTC\nmodel: m/x\ndb_path: {tmp_path / 'sigbot.db'}\npersona_path: {tmp_path / 'p.md'}\n")
    env = {"SIGNAL_API_URL": "http://signal", "LLM_BASE_URL": "http://llm/v1", "LLM_API_KEY": "key"}
    run_console(load_config(path, env, optional=REQUIRED), initial_tab="chat")
    assert opened == ["setup"] and not (tmp_path / "sigbot.db").exists()

    from sigbot.onboarding import save_identity
    from sigbot.settings import Settings
    from sigbot.store import Store

    cfg = load_config(path, env, optional=REQUIRED)
    settings = Settings(Store(cfg.db_path), cfg)
    save_identity(settings.store, "+15555550100", "uuid-bot")
    settings.set("dm_allowlist", ["uuid-alice"])
    settings.set("operator", "uuid-alice")
    run_console(load_config(path, env, optional=REQUIRED), initial_tab="chat")
    assert opened == ["setup", "chat"]


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [(116, 28), (80, 24)])
async def test_setup_list_fits_its_width_with_coloured_marks(size):
    from textual.widgets import DataTable

    from sigbot.tui.style import CELL
    from tests.tui_scenarios import console_scenario

    app = console_scenario("setup")
    async with app.run_test(size=size) as pilot:
        await pilot.pause(0.3)
        table = app.setup_tab().query_one("#setup-table", DataTable)
        assert table.virtual_size.width <= table.scrollable_content_region.width
        assert not table.show_horizontal_scrollbar
        assert {str(table.get_row_at(i)[0].style) for i in range(table.row_count)} == {CELL["done"]}


@pytest.mark.asyncio
async def test_setup_statuses_refit_when_the_terminal_narrows():
    from textual.widgets import DataTable

    from tests.tui_scenarios import console_scenario

    app = console_scenario("setup")
    async with app.run_test(size=(116, 28)) as pilot:
        await pilot.pause(0.3)
        await pilot.resize_terminal(80, 24)
        await pilot.pause()
        await pilot.pause()
        table = app.setup_tab().query_one("#setup-table", DataTable)
        assert table.virtual_size.width <= table.scrollable_content_region.width
