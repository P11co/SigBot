"""The Setup tab: the first-run checklist, and the screens that settle its steps in place."""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import replace

import httpx
from rich.style import Style
from rich.text import Text
from textual import events, on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.screen import ModalScreen
from textual.suggester import SuggestFromList
from textual.widgets import Checkbox, DataTable, Input, OptionList, SelectionList, Static
from textual.widgets.option_list import Option
from textual.widgets.selection_list import Selection

from sigbot import onboarding, settings_view
from sigbot.checks import Catalogue, CatalogueEntry
from sigbot.onboarding import DONE, TODO, Account, BridgeStatus, ReplyModelStatus
from sigbot.providers import split
from sigbot.signal_account import CAPTCHA_PREFIX, CAPTCHA_URL, BridgeError, qr_modules, qr_rows
from sigbot.tui.fit import FALLBACK, clipped, inner_width
from sigbot.tui.style import CELL

MARKS = {DONE: "✓", TODO: "→"}  # anything else waits on an earlier step
MARK_STYLES = {DONE: CELL["done"], TODO: CELL["todo"]}
# Exact colours, not the theme's: a phone camera needs full contrast whatever the terminal theme is.
QR_DARK, QR_LIGHT = "#000000", "#ffffff"

DIALOG_CSS = """
{name} {{ align: center middle; }}
{name} > Vertical {{ width: 86; max-width: 100%; height: auto; max-height: 100%;
                    border: round $primary; padding: 0 2; background: $surface; }}
{name} .dialog-help {{ margin-bottom: 1; }}
{name} .dialog-note {{ color: $warning; }}
{name} .dialog-keys {{ color: $text-muted; margin-top: 1; }}
"""


class PromptScreen(ModalScreen[str | None]):
    """Ask for one line of text. Enter returns it, Esc returns None.

    `check` returns why a value cannot be accepted ("" when it can): the screen then stays open
    and says so. `secret` hides what is typed. `suggestions` complete the value as it is typed
    (Right accepts). `enter` names what Enter does, for a prompt that another one follows."""

    DEFAULT_CSS = DIALOG_CSS.format(name="PromptScreen")
    BINDINGS = [Binding("escape", "cancel", "cancel", show=False)]

    def __init__(self, title: str, help_text: str, value: str = "", placeholder: str = "", *,
                 check: Callable[[str], str] | None = None, secret: bool = False,
                 suggestions: Iterable[str] = (), enter: str = "saves"):
        super().__init__()
        self.title_text, self.help_text, self.value, self.placeholder = title, help_text, value, placeholder
        self.check, self.secret, self.suggestions, self.enter = check, secret, list(suggestions), enter

    def compose(self) -> ComposeResult:
        with Vertical() as box:
            box.border_title = self.title_text
            yield Static(self.help_text, classes="dialog-help", markup=False)
            suggester = SuggestFromList(self.suggestions, case_sensitive=False) if self.suggestions else None
            yield Input(value=self.value, placeholder=self.placeholder, password=self.secret,
                        suggester=suggester, id="prompt-input")
            yield Static("", id="prompt-note", classes="dialog-note", markup=False)
            keys = [f"Enter {self.enter}", *(["Right takes the suggestion"] if self.suggestions else []), "Esc cancels"]
            yield Static(" · ".join(keys), classes="dialog-keys", markup=False)

    def on_mount(self) -> None:
        self.query_one("#prompt-input", Input).focus()

    @on(Input.Submitted)
    def submitted(self, event: Input.Submitted) -> None:
        value = event.value.strip()
        if self.check is not None and (problem := self.check(value)):
            self.query_one("#prompt-note", Static).update(problem)
            return
        self.dismiss(value)

    def action_cancel(self) -> None:
        self.dismiss(None)


class TimezoneScreen(ModalScreen[str | None]):
    """Choose a timezone from visible places; the text box only filters the list."""

    DEFAULT_CSS = DIALOG_CSS.format(name="TimezoneScreen") + """
    TimezoneScreen #timezone-list { height: 10; }
    """
    BINDINGS = [Binding("escape", "cancel", "cancel", show=False)]

    def __init__(self, current: str = ""):
        super().__init__()
        self.current = current
        self.matches: list[onboarding.TimezoneChoice] = []

    def compose(self) -> ComposeResult:
        with Vertical() as box:
            box.border_title = "Timezone"
            yield Static(
                "Choose your country or the nearest city in the same time zone. "
                "You can scroll the list, or type a place to filter it.",
                classes="dialog-help", markup=False)
            yield Input(placeholder="optional filter: country or city, for example Korea or Berlin",
                        id="timezone-filter")
            yield OptionList(id="timezone-list")
            yield Static("", id="timezone-note", classes="dialog-note", markup=False)
            yield Static("Type filters · Down to list · Enter chooses · Esc cancels",
                         classes="dialog-keys", markup=False)

    def on_mount(self) -> None:
        self.fill("")
        self.query_one("#timezone-filter", Input).focus()

    def fill(self, query: str) -> None:
        self.matches = onboarding.match_timezones(query)
        zones = self.query_one("#timezone-list", OptionList)
        zones.clear_options()
        zones.add_options(Option(choice.label, id=choice.zone) for choice in self.matches)
        ids = [choice.zone for choice in self.matches]
        if not query and self.current in ids:
            zones.highlighted = ids.index(self.current)
        else:
            zones.highlighted = 0 if self.matches else None
        note = "" if self.matches else "No matching timezone. Try your country or nearest large city."
        self.query_one("#timezone-note", Static).update(note)

    def on_key(self, event: events.Key) -> None:
        zones = self.query_one("#timezone-list", OptionList)
        if event.key == "down" and self.query_one("#timezone-filter", Input).has_focus and zones.option_count:
            event.stop()
            zones.focus()

    @on(Input.Changed, "#timezone-filter")
    def filtered(self, event: Input.Changed) -> None:
        self.fill(event.value)

    @on(Input.Submitted, "#timezone-filter")
    def filter_entered(self) -> None:
        if len(self.matches) == 1:
            self.dismiss(self.matches[0].zone)
        elif self.matches:
            self.query_one("#timezone-list", OptionList).focus()

    @on(OptionList.OptionSelected, "#timezone-list")
    def chosen(self, event: OptionList.OptionSelected) -> None:
        if event.option.id:
            self.dismiss(event.option.id)

    def action_cancel(self) -> None:
        self.dismiss(None)


MANUAL_MODEL = "__sigbot_type_model_id__"


async def fetch_model_catalogue(base_url: str, api_key: str) -> Catalogue:
    """Read the endpoint's model catalogue without keeping an HTTP client alive in the screen."""
    timeout = httpx.Timeout(15.0, connect=5.0)
    async with httpx.AsyncClient(timeout=timeout) as http:
        return await Catalogue.fetch(http, base_url, api_key)


def match_model_entries(query: str, entries: tuple[CatalogueEntry, ...]) -> list[CatalogueEntry]:
    """Entries whose id or display name contains every whitespace-separated part of `query`."""
    terms = query.lower().split()
    if not terms:
        return list(entries)
    return [entry for entry in entries
            if all(term in f"{entry.id} {entry.name}".lower() for term in terms)]


def model_sort_key(entry: CatalogueEntry) -> tuple[int, int, int]:
    """Usable reply models first, without pretending the catalogue order is a quality ranking."""
    if entry.tools is True and entry.images is True:
        capability = 0
    elif entry.tools is True and entry.images is None:
        capability = 1
    elif entry.tools is None:
        capability = 2
    elif entry.tools is True:  # explicitly text-only
        capability = 3
    else:
        capability = 4
    cost = 0 if entry.free is True else 1 if entry.free is None else 2
    return capability, cost, entry.position


def _fact(value: bool | None, yes: str, no: str) -> str:
    return yes if value is True else no if value is False else "unknown"


def model_label(entry: CatalogueEntry) -> str:
    """One compact line: the exact id first, then the facts a first-time operator needs."""
    parts = [
        "tools" if entry.tools is True else "no tools" if entry.tools is False else "tools?",
        "sees images" if entry.images is True else "text only" if entry.images is False else "images?",
    ]
    if entry.free is True:
        parts.append("free text")
    elif entry.free is False:
        parts.append("paid")
    return f"{entry.id} — {' · '.join(parts)}"


def model_detail(entry: CatalogueEntry) -> str:
    """What the highlight means, including uncertainty instead of hiding it."""
    parts = []
    if entry.name and entry.name != entry.id:
        parts.append(entry.name)
    parts.extend([
        f"tool calling: {_fact(entry.tools, 'yes', 'no')}",
        f"image input: {_fact(entry.images, 'yes', 'no')}",
        f"cost of ordinary text: {_fact(entry.free, 'free', 'paid')}",
    ])
    if entry.context_length:
        parts.append(f"context: {entry.context_length:,} tokens")
    warning = ""
    if entry.tools is False:
        warning = " — the bot's tools will not work with it"
    elif entry.images is False:
        warning = " — photos need a separate vision model"
    return " · ".join(parts) + warning


def model_offerings_update(cfg, settings, chosen: str, catalogue: Catalogue | None) -> list[str]:
    """Make the chosen default offerable in /model and drop offerings the endpoint no longer serves.

    Models belonging to a configured extra provider are not judged against the default endpoint's
    catalogue. Returns the dropped ids so the status line can disclose the cleanup.
    """
    existing = [model for model in settings.get("models") if model != chosen]
    available = catalogue.models if catalogue is not None and catalogue.models is not None else None
    kept, dropped = [], []
    for model in existing:
        provider, real = split(cfg, model)
        if available is None or provider is not None or real in available:
            kept.append(model)
        else:
            dropped.append(model)
    updated = list(dict.fromkeys([chosen, *kept]))
    if updated != settings.get("models"):
        settings.set("models", updated)
    return dropped


class ModelScreen(ModalScreen[str | None]):
    """Choose a reply model from the endpoint's live catalogue, with a manual escape hatch."""

    DEFAULT_CSS = DIALOG_CSS.format(name="ModelScreen") + """
    ModelScreen #model-list { height: 8; }
    ModelScreen #model-detail { min-height: 1; }
    """
    BINDINGS = [Binding("escape", "cancel", "cancel", show=False)]

    def __init__(self, base_url: str, api_key: str, current: str, loader):
        super().__init__()
        self.base_url, self.api_key, self.current, self.loader = base_url, api_key, current, loader
        self.catalogue: Catalogue | None = None
        self.entries: tuple[CatalogueEntry, ...] = ()
        self.matches: list[CatalogueEntry] = []

    def compose(self) -> ComposeResult:
        with Vertical() as box:
            box.border_title = "Reply model"
            yield Static(
                "Choose the model that writes the bot's replies. The list is read live from your "
                "endpoint; models not marked free may cost money. Prefer one with tool calling, "
                "and image input unless photos do not matter. The order is not a quality ranking.",
                classes="dialog-help", markup=False)
            yield Input(placeholder="optional filter: provider or model, for example gemma or nemotron",
                        id="model-filter")
            yield OptionList(id="model-list")
            yield Static("", id="model-detail", markup=False)
            yield Static("", id="model-note", classes="dialog-note", markup=False)
            yield Static("Type filters · Down to list · Enter chooses · Esc cancels",
                         classes="dialog-keys", markup=False)

    def on_mount(self) -> None:
        self.query_one("#model-filter", Input).focus()
        self.query_one("#model-note", Static).update(
            f"asking {onboarding.endpoint_host(self.base_url) or 'the endpoint'} for its models…")
        self.load_catalogue()

    @work(exclusive=True, group="model-catalogue")
    async def load_catalogue(self) -> None:
        if not self.base_url:
            self.catalogue = Catalogue("", None, "no model endpoint is configured")
        else:
            try:
                self.catalogue = await self.loader(self.base_url, self.api_key)
            except Exception as e:  # the manual fallback must survive a broken custom loader too
                self.catalogue = Catalogue(self.base_url, None, str(e) or type(e).__name__)
        self.entries = tuple(sorted(self.catalogue.entries(), key=model_sort_key))
        self.fill(self.query_one("#model-filter", Input).value)

    def fill(self, query: str) -> None:
        if self.catalogue is None:
            return
        self.matches = match_model_entries(query, self.entries)
        models = self.query_one("#model-list", OptionList)
        models.clear_options()
        models.add_option(Option("Type a model id yourself instead", id=MANUAL_MODEL))
        models.add_options(Option(Text(model_label(entry), no_wrap=True), id=entry.id) for entry in self.matches)
        ids = [entry.id for entry in self.matches]
        if not query and self.current in ids:
            models.highlighted = 1 + ids.index(self.current)
        else:
            models.highlighted = 1 if self.matches else 0
        self.show_detail(models.highlighted)
        self.show_note(query)
        if not self.entries:
            models.focus()

    def show_note(self, query: str) -> None:
        note = ""
        if self.catalogue is None:
            note = ""
        elif self.catalogue.models is None:
            error = self.catalogue.error or "no answer"
            refusal = " The endpoint refused the key." if "401" in error or "403" in error else ""
            note = f"Could not read the model list: {error}.{refusal} You can still type a model id yourself."
        elif not self.entries:
            note = "The endpoint returned an empty model list. You can still type a model id yourself."
        elif query and not self.matches:
            note = "No matching model. Type a different filter, or choose the manual entry."
        self.query_one("#model-note", Static).update(note)

    def show_detail(self, highlighted: int | None) -> None:
        detail = self.query_one("#model-detail", Static)
        models = self.query_one("#model-list", OptionList)
        if highlighted is None or not 0 <= highlighted < models.option_count:
            detail.update("")
            return
        option_id = models.get_option_at_index(highlighted).id
        if option_id == MANUAL_MODEL:
            detail.update("For an endpoint whose list is incomplete, or a configured provider-prefixed id.")
            return
        entry = next((entry for entry in self.entries if entry.id == option_id), None)
        detail.update(model_detail(entry) if entry else "")

    def on_key(self, event: events.Key) -> None:
        models = self.query_one("#model-list", OptionList)
        if event.key == "down" and self.query_one("#model-filter", Input).has_focus and models.option_count:
            event.stop()
            models.focus()

    @on(Input.Changed, "#model-filter")
    def filtered(self, event: Input.Changed) -> None:
        self.fill(event.value)

    @on(Input.Submitted, "#model-filter")
    def filter_entered(self, event: Input.Submitted) -> None:
        typed = event.value.strip()
        exact = next((entry for entry in self.entries if entry.id.lower() == typed.lower()), None)
        if exact is not None:
            self.dismiss(exact.id)
        elif len(self.matches) == 1:
            self.dismiss(self.matches[0].id)
        elif self.matches:
            self.query_one("#model-list", OptionList).focus()
        else:
            self.show_note(event.value)

    @on(OptionList.OptionHighlighted, "#model-list")
    def highlighted_model(self, event: OptionList.OptionHighlighted) -> None:
        self.show_detail(event.option_index)

    @on(OptionList.OptionSelected, "#model-list")
    def chosen(self, event: OptionList.OptionSelected) -> None:
        if event.option.id:
            self.dismiss(event.option.id)

    def action_cancel(self) -> None:
        self.dismiss(None)


class AccountScreen(ModalScreen[Account | None]):
    """Give the bot a Signal account: use one the bridge already holds, register a number, or link
    to an existing account. Returns the account with its id, or None when cancelled."""

    DEFAULT_CSS = DIALOG_CSS.format(name="AccountScreen") + """
    AccountScreen #account-qr-scroll { height: auto; max-height: 40; }
    AccountScreen #account-qr { width: auto; }
    """
    BINDINGS = [Binding("escape", "cancel", "cancel", show=False)]

    REGISTER, LINK = "register", "link"

    def __init__(self, bridge, accounts: tuple[Account, ...], bot_name: str):
        super().__init__()
        self.bridge = bridge
        self.accounts = accounts
        self.bot_name = bot_name
        self.stage = "choose"
        self.number = ""
        self.known: set[str] = set()
        self.busy = False

    def compose(self) -> ComposeResult:
        with Vertical() as box:
            box.border_title = "Bot's Signal account"
            yield Static("", id="account-help", classes="dialog-help", markup=False)
            yield OptionList(id="account-choices")
            with VerticalScroll(id="account-qr-scroll"):
                yield Static("", id="account-qr")
            yield Input(id="account-input")
            yield Checkbox("Call this number instead of sending an SMS", id="account-voice")
            yield Static("", id="account-note", classes="dialog-note", markup=False)
            yield Static("", id="account-keys", classes="dialog-keys", markup=False)

    def on_mount(self) -> None:
        choices = self.query_one("#account-choices", OptionList)
        for account in self.accounts:
            choices.add_option(Option(f"Use {account.number}, already on the bridge", id=f"use:{account.number}"))
        choices.add_option(Option("Register a number for the bot", id=self.REGISTER))
        choices.add_option(Option("Link to an existing Signal account (QR code)", id=self.LINK))
        choices.highlighted = 0
        self.show_stage("choose")

    # --- stages ---

    def show_stage(self, stage: str, note: str = "") -> None:
        """Show the widgets one stage uses and put the keyboard on the one to act in."""
        self.stage = stage
        choices = self.query_one("#account-choices", OptionList)
        entry = self.query_one("#account-input", Input)
        choices.display = stage == "choose"
        entry.display = stage in ("number", "captcha", "code", "uuid")
        self.query_one("#account-voice", Checkbox).display = stage == "captcha"
        self.query_one("#account-qr-scroll").display = stage == "link"
        help_text, placeholder, keys = {
            "choose": ("How should the bot get its Signal account?", "", "Enter chooses · Esc cancels"),
            "number": ("The number the bot will use, in international format: +, country code, number. "
                       "It must be able to receive one SMS or one call.", "+15555550100",
                       "Enter continues · Esc cancels"),
            "captcha": (f"Signal wants a captcha before it sends the code to {self.number}.\n\n"
                        f"1. In a browser, open  {CAPTCHA_URL}\n"
                        "2. Solve the captcha.\n"
                        '3. Right-click "Open Signal" and copy the link.\n'
                        f"4. Paste it here. It starts with {CAPTCHA_PREFIX}\n\n"
                        "The link is good for a minute or two.", CAPTCHA_PREFIX + "…",
                        "Enter requests the code · Tab reaches the call option · Esc cancels"),
            "code": (f"Signal has sent a six-digit code to {self.number}. Type it here.\n\n"
                     "Nothing after a minute? Press Esc, start again with a new captcha, and tick the call option.",
                     "123456", "Enter verifies · Esc cancels"),
            "uuid": (f"{self.number} is registered, but the bridge does not report the account's id.\n\n"
                     "On the host, run:  jq . signal-data/data/accounts.json\n"
                     "and paste the account's uuid here.", "00000000-0000-0000-0000-000000000000",
                     "Enter saves · Esc cancels"),
            "link": ("On the phone that has the Signal account: Settings → Linked devices → Link new device, "
                     "then scan this code. This screen closes by itself once the phone confirms.",
                     "", "Esc cancels"),
        }[stage]
        self.query_one("#account-help", Static).update(help_text)
        self.query_one("#account-keys", Static).update(keys)
        self.note(note)
        if entry.display:
            entry.value = ""
            entry.placeholder = placeholder
            entry.focus()
        elif stage == "choose":
            choices.focus()
        else:
            self.query_one("#account-qr-scroll").focus()

    def note(self, text: str) -> None:
        self.query_one("#account-note", Static).update(text)

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(OptionList.OptionSelected, "#account-choices")
    def chosen(self, event: OptionList.OptionSelected) -> None:
        choice = event.option.id or ""
        if choice == self.REGISTER:
            self.show_stage("number")
        elif choice == self.LINK:
            self.known = {account.number for account in self.accounts}
            self.show_stage("link", "asking the bridge for a code…")
            self.start_link()
        else:
            self.number = choice.removeprefix("use:")
            self.finish()

    @on(Input.Submitted, "#account-input")
    def entered(self, event: Input.Submitted) -> None:
        value = event.value.strip()
        if self.busy or not value:
            return
        if self.stage == "number":
            if not (value.startswith("+") and value[1:].isdigit() and len(value) >= 8):
                self.note("That is not a number in international format, for example +15555550100.")
                return
            self.number = value
            self.show_stage("captcha")
        elif self.stage == "captcha":
            if not value.startswith(CAPTCHA_PREFIX):
                self.note(f"That is not the captcha link: it starts with {CAPTCHA_PREFIX}")
                return
            self.request_code(value, self.query_one("#account-voice", Checkbox).value)
        elif self.stage == "code":
            self.verify_code(value.replace("-", "").replace(" ", ""))
        elif self.stage == "uuid":
            self.dismiss(Account(self.number, value))

    # --- bridge work ---

    @work(exclusive=True, group="account")
    async def request_code(self, captcha: str, voice: bool) -> None:
        self.busy = True
        self.note("asking Signal to call…" if voice else "asking Signal to send the code…")
        try:
            await self.bridge.register(self.number, captcha, voice=voice)
        except BridgeError as e:
            self.note(f"Signal refused: {e}. Get a new captcha link and paste it.")
            return
        finally:
            self.busy = False
        self.show_stage("code")

    @work(exclusive=True, group="account")
    async def verify_code(self, code: str) -> None:
        self.busy = True
        self.note("verifying…")
        try:
            await self.bridge.verify(self.number, code)
        except BridgeError as e:
            self.note(f"Signal refused the code: {e}")
            return
        finally:
            self.busy = False
        try:  # a registered account shows under the bot's name; a failure here costs nothing
            await self.bridge.set_profile_name(self.number, self.bot_name)
        except BridgeError:
            pass
        self.finish()

    @work(exclusive=True, group="account-finish")
    async def finish(self) -> None:
        """Close with the account once its id is known, or ask for the id when the bridge has none."""
        self.note("reading the account…")
        try:
            uuid = await self.bridge.account_uuid(self.number)
        except BridgeError as e:
            self.note(f"The bridge did not answer: {e}")
            return
        if uuid:
            self.dismiss(Account(self.number, uuid))
        else:
            self.show_stage("uuid")

    @work(exclusive=True, group="account")
    async def start_link(self) -> None:
        try:
            rows = qr_rows(qr_modules(await self.bridge.link_qr(self.bot_name)))
        except BridgeError as e:
            self.note(f"No QR code: {e}")
            return
        picture = Text()
        for row in rows:
            for upper, lower in row:
                picture.append("▀", Style(color=QR_DARK if upper else QR_LIGHT, bgcolor=QR_DARK if lower else QR_LIGHT))
            picture.append("\n")
        self.query_one("#account-qr", Static).update(picture)
        self.note("Too small to scan? Make the terminal taller, or open "
                  f"http://localhost:8080/v1/qrcodelink?device_name={self.bot_name} in a browser on the host.")
        self.set_interval(2.0, self.look_for_linked)

    @work(exclusive=True, group="account-poll")
    async def look_for_linked(self) -> None:
        if self.stage != "link":
            return
        try:
            accounts = await self.bridge.accounts()
        except BridgeError:
            return
        fresh = [account for account in accounts if account.number not in self.known]
        if fresh:
            self.number = fresh[0].number
            self.stage = "linked"
            self.finish()


class OperatorScreen(ModalScreen[dict | None]):
    """Pick the operator from the people the bot's account has seen, or paste an id.
    Returns {uuid, number, name}."""

    DEFAULT_CSS = DIALOG_CSS.format(name="OperatorScreen") + """
    OperatorScreen OptionList { max-height: 12; }
    """
    BINDINGS = [
        Binding("escape", "cancel", "cancel", show=False),
        Binding("ctrl+r", "reload", "look again", show=False),
    ]

    def __init__(self, bridge, account: Account):
        super().__init__()
        self.bridge = bridge
        self.account = account
        self.people: dict[str, dict] = {}

    def compose(self) -> ComposeResult:
        with Vertical() as box:
            box.border_title = "You (the operator)"
            yield Static(
                "Which of these is you? The bot will answer your private messages and send its notices to you.\n\n"
                f"Not listed? Send {self.account.number} a private message from your phone, then press Ctrl+R.",
                classes="dialog-help", markup=False)
            yield OptionList(id="operator-people")
            yield Input(placeholder="or paste your own Signal id (uuid) and press Enter", id="operator-input")
            yield Static("", id="operator-note", classes="dialog-note", markup=False)
            yield Static("Enter chooses · Tab moves between the list and the box · Ctrl+R looks again · Esc cancels",
                         classes="dialog-keys", markup=False)

    def on_mount(self) -> None:
        self.action_reload()

    def action_cancel(self) -> None:
        self.dismiss(None)

    @work(exclusive=True)
    async def action_reload(self) -> None:
        note = self.query_one("#operator-note", Static)
        people_list = self.query_one("#operator-people", OptionList)
        note.update("asking the bridge who the bot has seen…")
        try:
            people = await self.bridge.people(self.account.number) if self.bridge is not None else []
            error = "" if self.bridge is not None else "the Signal bridge is not configured"
        except BridgeError as e:
            people, error = [], str(e)
        people = [p for p in people if p["uuid"] != self.account.uuid and p["number"] != self.account.number]
        self.people = {person["uuid"]: person for person in people}
        people_list.clear_options()
        for person in people:
            label = " · ".join(part for part in (person["name"], person["number"]) if part) or person["uuid"]
            people_list.add_option(Option(label, id=person["uuid"]))
        people_list.display = bool(people)
        people_list.highlighted = 0 if people else None
        if error:
            note.update(f"Could not ask the bridge: {error}. You can still paste your id.")
        elif not people:
            note.update("The bot has not seen anyone yet.")
        else:
            note.update("")
        (people_list if people else self.query_one("#operator-input", Input)).focus()

    @on(OptionList.OptionSelected, "#operator-people")
    def picked(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(self.people[event.option.id])

    @on(Input.Submitted, "#operator-input")
    def pasted(self, event: Input.Submitted) -> None:
        value = event.value.strip()
        if value:
            self.dismiss(self.people.get(value) or {"uuid": value, "number": "", "name": ""})


class GroupsScreen(ModalScreen[list[str] | None]):
    """Tick the groups the bot answers in. Returns the chosen internal ids."""

    DEFAULT_CSS = DIALOG_CSS.format(name="GroupsScreen") + """
    GroupsScreen SelectionList { max-height: 14; }
    """
    BINDINGS = [
        Binding("escape", "cancel", "cancel", show=False),
        Binding("ctrl+r", "reload", "look again", show=False),
        Binding("ctrl+s", "save", "save", show=False),
    ]

    def __init__(self, bridge, account: Account, serving: list[str]):
        super().__init__()
        self.bridge = bridge
        self.account = account
        self.serving = list(serving)
        self.listed: list[str] = []

    def compose(self) -> ComposeResult:
        with Vertical() as box:
            box.border_title = "Groups"
            yield Static(
                "Tick the groups the bot should answer in.\n\n"
                f"Not listed? Add {self.account.number} to the group from your phone, then press Ctrl+R.",
                classes="dialog-help", markup=False)
            yield SelectionList(id="groups-list")
            yield Static("", id="groups-note", classes="dialog-note", markup=False)
            yield Static("Space ticks · Ctrl+S saves · Ctrl+R looks again · Esc cancels",
                         classes="dialog-keys", markup=False)

    def on_mount(self) -> None:
        self.action_reload()

    def action_cancel(self) -> None:
        self.dismiss(None)

    @work(exclusive=True)
    async def action_reload(self) -> None:
        note = self.query_one("#groups-note", Static)
        groups_list = self.query_one("#groups-list", SelectionList)
        note.update("asking the bridge which groups the bot is in…")
        try:
            groups = await self.bridge.groups(self.account.number) if self.bridge is not None else []
            error = "" if self.bridge is not None else "the Signal bridge is not configured"
        except BridgeError as e:
            groups, error = [], str(e)
        self.listed = [group["internal_id"] for group in groups]
        groups_list.clear_options()
        for group in groups:
            members = f"{group['members']} member{'s' if group['members'] != 1 else ''}"
            groups_list.add_option(Selection(
                f"{group['name'] or group['internal_id']} · {members}", group["internal_id"],
                group["internal_id"] in self.serving))
        if error:
            note.update(f"Could not ask the bridge: {error}")
        elif not groups:
            note.update("The bot is not in any group yet.")
        else:
            note.update("")
        groups_list.highlighted = 0 if groups else None
        groups_list.focus()

    def action_save(self) -> None:
        """The ticked groups, plus any served group the bridge did not list: not seeing a group
        here is no reason to stop serving it."""
        ticked = list(self.query_one("#groups-list", SelectionList).selected)
        kept = [group for group in self.serving if group not in self.listed]
        self.dismiss(kept + ticked)


class SetupTab(Vertical):
    """The checklist of what a new install needs, in order. Enter settles the selected step."""

    BINDINGS = [Binding("r", "refresh", "look again")]

    def __init__(self, app):
        super().__init__(id="setup-root")
        self.app_ref = app
        self.bridge_status = BridgeStatus()
        self.model_catalogue: Catalogue | None = None
        self.catalogue_identity: tuple[str, str] | None = None
        self.catalogue_loading: tuple[str, str] | None = None
        self.steps: list[onboarding.Step] = []
        self.laid_out_width = 0  # the table width the statuses were last clipped for

    def compose(self) -> ComposeResult:
        yield Static("", id="setup-summary", markup=False)
        with Horizontal(id="setup-main"):
            yield DataTable(id="setup-table")
            with VerticalScroll(id="setup-detail-scroll"):
                yield Static("", id="setup-detail", markup=False)
        yield Static("", id="setup-status", markup=False)

    def on_mount(self) -> None:
        table = self.query_one("#setup-table", DataTable)
        table.cursor_type = "row"
        self.refresh_steps(select_next=True)
        self.check_bridge()

    @property
    def settings(self):
        return self.app_ref.settings_obj

    @property
    def cfg(self):
        return self.app_ref.cfg

    def account(self) -> Account:
        return Account(self.cfg.bot_number, self.cfg.bot_uuid)

    def focus_default(self) -> None:
        self.query_one("#setup-table", DataTable).focus()

    def status(self, text: str) -> None:
        self.query_one("#setup-status", Static).update(text)

    def on_resize(self) -> None:
        # Statuses are clipped to the table's width, so a new width redraws them, after layout.
        self.call_after_refresh(self.refit)

    def refit(self) -> None:
        if self.steps and self.query_one("#setup-table", DataTable).size.width != self.laid_out_width:
            self.refresh_steps()

    def selected(self) -> onboarding.Step | None:
        if not self.steps:
            return None
        row = self.query_one("#setup-table", DataTable).cursor_row
        return self.steps[max(0, min(row, len(self.steps) - 1))]

    def refresh_steps(self, select_next: bool = False) -> None:
        """Recompute and redraw the checklist. The cursor stays on its step, or moves to the first
        open one when asked to."""
        table = self.query_one("#setup-table", DataTable)
        keep = self.selected().key if self.steps and not select_next else ""
        self.steps = onboarding.checklist(self.cfg, self.settings, self.bridge_status, docker=onboarding.in_docker(),
                                          model_status=self.reply_model_status())
        # Columns too: a kept column only ever widens, and the statuses must fit the table's width.
        table.clear(columns=True)
        table.add_column("", key="mark")
        table.add_column("Step", key="step")
        table.add_column("Status", key="status")
        titles = [f"{number}. {step.title}" for number, step in enumerate(self.steps, 1)]
        inner = inner_width(table, 3)
        room = inner - 1 - max(map(len, titles), default=0) if inner else FALLBACK
        self.laid_out_width = table.size.width
        for title, step in zip(titles, self.steps):
            if step.required or step.state == DONE:
                mark = Text(MARKS.get(step.state, "·"), style=MARK_STYLES.get(step.state, CELL["waiting"]))
            else:
                mark = Text("○", style=CELL["waiting"])  # optional and not done
            table.add_row(mark, Text(title), Text(clipped(step.summary, room)), key=step.key)
        keys = [step.key for step in self.steps]
        open_steps = onboarding.outstanding(self.steps)
        # where the cursor goes when asked to move on: the next required step, else whatever is left
        onward = open_steps or [step for step in self.steps if step.state != DONE]
        if keep in keys:
            table.move_cursor(row=keys.index(keep))
        elif onward:
            table.move_cursor(row=keys.index(onward[0].key))
        done = sum(1 for step in self.steps if step.required and step.state == DONE)
        total = sum(1 for step in self.steps if step.required)
        if open_steps:
            summary = Content.assemble(f"Setup · {done} of {total} done · next: ",
                                       (open_steps[0].title, "$text"))
        else:
            summary = Content.assemble(
                f"Setup · all {total} done · start the bot with  ",
                (onboarding.start_command(onboarding.in_docker()), "$secondary"),
                "\nThen the Chat tab (F4) is your private chat with it.",
            )
        self.query_one("#setup-summary", Static).update(summary)
        self.show_detail()
        self.app_ref.refresh_bindings()
        self.maybe_validate_reply_model()

    def show_detail(self) -> None:
        step = self.selected()
        if step is None:
            return
        state = {DONE: "Done", TODO: "To do"}.get(step.state, "Waiting")
        if not step.required and step.state != DONE:
            state = "Optional"
        self.query_one("#setup-detail", Static).update(f"{step.title}\n{state}: {step.summary}\n\n{step.how}")

    @on(DataTable.RowHighlighted, "#setup-table")
    def highlighted(self) -> None:
        self.show_detail()

    @on(DataTable.RowSelected, "#setup-table")
    def run_selected(self) -> None:
        step = self.selected()
        if step is None:
            return
        if not step.action:
            self.status(f"{step.title} is set in a file, not here: the pane on the right says where.")
        elif step.state not in (DONE, TODO):
            self.status(f"{step.title} {step.summary}: do the earlier steps first.")
        else:
            getattr(self, f"do_{step.action}")()

    def action_refresh(self) -> None:
        self.status("looking again…")
        self.catalogue_identity = None  # let a failed or stale model-list answer be retried too
        self.model_catalogue = None
        self.refresh_steps()
        self.check_bridge()

    # --- the steps' actions ---

    @work(exclusive=True, group="bridge")
    async def check_bridge(self) -> None:
        bridge = self.app_ref.bridge
        if bridge is None:
            self.bridge_status = BridgeStatus(checked=True, error="SIGNAL_API_URL is not set")
        else:
            try:
                self.bridge_status = BridgeStatus(checked=True, accounts=tuple(await bridge.accounts()))
            except BridgeError as e:
                self.bridge_status = BridgeStatus(checked=True, error=str(e))
        self.refresh_steps()
        self.status("")

    def reply_model_status(self) -> ReplyModelStatus:
        """Validation of the current reply model against the last catalogue this setup session read."""
        catalogue = self.model_catalogue
        identity = (self.cfg.llm_base_url, self.cfg.llm_api_key)
        if self.settings is None or catalogue is None or self.catalogue_identity != identity:
            return ReplyModelStatus()
        model = self.settings.get("model")
        if not model:
            return ReplyModelStatus()
        confirmed = onboarding.reply_model_confirmed(self.settings.store, self.cfg.llm_base_url, model)
        if catalogue.models is None:
            return ReplyModelStatus(checked=True, error=catalogue.error, confirmed=confirmed)
        provider, real = split(self.cfg, model)
        if provider is not None:  # this catalogue is only the default endpoint's
            return ReplyModelStatus(confirmed=confirmed)
        info = catalogue.info(real)
        return ReplyModelStatus(checked=True, error=info.error, found=info.found,
                                tools=info.tools, images=info.images, confirmed=confirmed)

    def maybe_validate_reply_model(self) -> None:
        """Read the catalogue once for an already-configured model while setup is visible.

        Fresh installs have no model yet, so they make no network call until the operator opens the
        picker. The picker itself caches its answer back here after a choice.
        """
        if self.app_ref.active_tab() != "setup" or self.settings is None or not self.settings.get("model"):
            return
        if not self.cfg.llm_base_url or "llm_base_url" in self.cfg.missing or "llm_api_key" in self.cfg.missing:
            return
        identity = (self.cfg.llm_base_url, self.cfg.llm_api_key)
        if identity == self.catalogue_loading:
            return
        if identity == self.catalogue_identity and self.model_catalogue is not None:
            return
        self.catalogue_loading = identity
        self.validate_reply_model(identity)

    @work(exclusive=True, group="reply-model-catalogue")
    async def validate_reply_model(self, identity: tuple[str, str]) -> None:
        loader = getattr(self.app_ref, "model_catalogue_loader", None) or fetch_model_catalogue
        try:
            try:
                catalogue = await loader(*identity)
            except Exception as e:
                catalogue = Catalogue(identity[0], None, str(e) or type(e).__name__)
        finally:
            if self.catalogue_loading == identity:
                self.catalogue_loading = None
        blocking = False
        if identity == (self.cfg.llm_base_url, self.cfg.llm_api_key):
            self.catalogue_identity = identity
            self.model_catalogue = catalogue
            status = self.reply_model_status()
            blocking = (status.checked and not status.error and not status.confirmed
                        and (status.found is False or status.tools is False))
        self.refresh_steps(select_next=blocking)

    def do_check_bridge(self) -> None:
        self.action_refresh()

    def do_create_database(self) -> None:
        if self.settings is None:
            self.app_ref.create_database()
            self.status("database created from this config.yaml")
        self.refresh_steps(select_next=True)

    def do_model_key(self) -> None:
        """Ask for whatever no file sets: the endpoint, then its key. Nothing is saved until both
        prompts are answered."""
        cfg, store = self.cfg, self.app_ref.store_obj
        saved_url, _ = onboarding.saved_endpoint(store)

        def save(base_url: str, key: str) -> None:
            onboarding.save_endpoint(store, base_url, key)
            onboarding.adopt_saved(cfg, store)
            host = onboarding.endpoint_host(base_url)
            other = host != onboarding.endpoint_host(onboarding.DEFAULT_ENDPOINT)
            self.status(f"the bot's models come from {host}"
                        + (": check that the reply model is one it serves" if other else ""))
            self.refresh_steps(select_next=True)

        def ask_key(base_url: str) -> None:
            if not onboarding.settable(cfg, "llm_api_key"):  # .env has the key: only the endpoint was missing
                save(base_url, "")
                return
            host = onboarding.endpoint_host(base_url)
            self.app_ref.push_screen(PromptScreen(
                "Model key", f"The API key for {host}. It is saved in the database and never shown again.",
                secret=True, check=lambda value: "" if value else "Paste the key, or press Esc to cancel."),
                lambda key: save(base_url, key) if key else None)

        if not onboarding.settable(cfg, "llm_base_url"):
            ask_key(cfg.llm_base_url)
            return
        self.app_ref.push_screen(PromptScreen(
            "Model endpoint",
            "The OpenAI-compatible endpoint the bot's models come from. OpenRouter is filled in; "
            "replace it with any other, for example https://integrate.api.nvidia.com/v1 or a server of your own.",
            value=cfg.llm_base_url or saved_url or onboarding.DEFAULT_ENDPOINT, check=onboarding.endpoint_error,
            enter="continues" if onboarding.settable(cfg, "llm_api_key") else "saves"),
            lambda base_url: ask_key(base_url) if base_url else None)

    def do_timezone(self) -> None:
        def save(zone: str | None) -> None:
            if zone is None:
                return
            zone = onboarding.canonical_timezone(zone)
            onboarding.save_timezone(self.app_ref.store_obj, zone)
            onboarding.adopt_saved(self.cfg, self.app_ref.store_obj)
            self.status(f"the timezone is {zone}")
            self.refresh_steps(select_next=True)

        current = self.cfg.timezone if "timezone" in self.cfg.saved else ""
        self.app_ref.push_screen(TimezoneScreen(current), save)

    def do_edit_model(self) -> None:
        def save_model(value: str, catalogue: Catalogue | None) -> None:
            if catalogue is not None:
                self.catalogue_identity = (self.cfg.llm_base_url, self.cfg.llm_api_key)
                self.model_catalogue = catalogue
            result = settings_view.write_editor(self.settings, "model", value)
            if result.ok:
                onboarding.save_reply_model_confirmation(self.app_ref.store_obj, self.cfg.llm_base_url, value)
                dropped = model_offerings_update(self.cfg, self.settings, value, catalogue)
                message = result.message
                if dropped:
                    message += f" — removed from /model because the endpoint does not serve them: {', '.join(dropped)}"
                provider, real = split(self.cfg, value)
                if provider is None and catalogue is not None and catalogue.models is not None:
                    if warnings := catalogue.warnings(real, images=True):
                        message += " — WARNING: " + "; ".join(warnings)
                self.status(message)
            else:
                self.status(result.message)
            self.refresh_steps(select_next=result.ok)

        base_loader = getattr(self.app_ref, "model_catalogue_loader", None) or fetch_model_catalogue
        loader = base_loader
        identity = (self.cfg.llm_base_url, self.cfg.llm_api_key)
        cached = self.model_catalogue
        if cached is not None and self.catalogue_identity == identity and cached.models is not None:
            async def cached_loader(base_url: str, api_key: str) -> Catalogue:
                if (base_url, api_key) == identity:
                    return cached
                return await base_loader(base_url, api_key)
            loader = cached_loader
        screen = ModelScreen(self.cfg.llm_base_url, self.cfg.llm_api_key, self.settings.get("model"), loader)

        def open_manual() -> None:
            self.app_ref.push_screen(PromptScreen(
                "Reply model", "The exact model id, as the endpoint or a configured provider knows it. "
                "It is not checked before saving.",
                value=self.settings.get("model"), placeholder="vendor/model-name",
                check=lambda value: "" if value else "Type a model id, or press Esc to cancel."),
                lambda value: save_model(value, screen.catalogue) if value else None)

        def chosen(value: str | None) -> None:
            if value is None:
                return
            if value == MANUAL_MODEL:
                open_manual()
            else:
                save_model(value, screen.catalogue)

        self.app_ref.push_screen(screen, chosen)

    def do_account(self) -> None:
        def save(account: Account | None) -> None:
            if account is None:
                return
            onboarding.save_identity(self.app_ref.store_obj, account.number, account.uuid)
            self.cfg.bot_number, self.cfg.bot_uuid = account.number, account.uuid
            self.cfg.missing = tuple(key for key in self.cfg.missing if key not in ("bot_number", "bot_uuid"))
            if account.number not in {held.number for held in self.bridge_status.accounts}:
                # the bridge gained this account after it was last asked; the next look confirms it
                self.bridge_status = replace(self.bridge_status, accounts=(*self.bridge_status.accounts, account))
            self.status(f"the bot is {account.number}")
            self.refresh_steps(select_next=True)
            self.check_bridge()

        self.app_ref.push_screen(
            AccountScreen(self.app_ref.bridge, self.bridge_status.accounts, self.cfg.bot_name), save)

    def do_operator(self) -> None:
        def save(person: dict | None) -> None:
            if person is None:
                return
            uuid = person["uuid"]
            allowed = list(self.settings.get("dm_allowlist"))
            try:
                if uuid not in allowed:
                    self.settings.set("dm_allowlist", [*allowed, uuid])
                self.settings.set("operator", uuid)
            except Exception as e:
                self.status(f"operator: {e}")
                return
            if person["number"]:
                self.app_ref.store_obj.learn_identity(uuid, person["number"])
            if person["name"]:
                self.cfg.add_member(uuid, person["name"])
            self.status(f"the operator is {person['name'] or uuid}")
            self.refresh_steps(select_next=True)
            self.app_ref.refresh_chat()

        self.app_ref.push_screen(OperatorScreen(self.app_ref.bridge, self.account()), save)

    def do_groups(self) -> None:
        def save(groups: list[str] | None) -> None:
            if groups is None:
                return
            try:
                self.settings.set("group_ids", groups)
            except Exception as e:
                self.status(f"group_ids: {e}")
                return
            self.status(f"the bot answers in {len(groups)} group{'s' if len(groups) != 1 else ''}")
            self.refresh_steps()

        self.app_ref.push_screen(
            GroupsScreen(self.app_ref.bridge, self.account(), self.settings.get("group_ids")), save)
