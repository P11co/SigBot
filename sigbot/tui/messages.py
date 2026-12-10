"""The transcript's widgets: one per Item, a glyph column and a body that Textual wraps, so a
continuation line hangs under its text at any width and no code measures cells by hand."""
from __future__ import annotations

import time
from collections.abc import Callable

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content, Span
from textual.css.query import NoMatches
from textual.reactive import reactive
from textual.widgets import Static

from sigbot.formatting import styled_spans
from sigbot.tui.transcript import Item, visible_steps

SIGNAL_STYLES = {"**": "bold", "*": "italic", "~": "strike", "||": "reverse", "`": "$secondary", "```": "$secondary"}
GLYPHS = {"user": "›", "queued": "›", "stale": "›", "bot": "●", "note": "!"}
STEP_GLYPHS = {"model": "✻", "reasoning": " ", "tool": "→", "result": "⎿", "draft": "✎", "unsent": "✎", "exception": "!"}
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


def signal_content(text: str) -> Content:
    """A reply as the phone shows it: Signal's five styles, nothing else."""
    plain, spans = styled_spans(text)
    return Content(plain, [Span(start, end, SIGNAL_STYLES[marker]) for start, end, marker in spans])


class Row(Horizontal):
    """Glyph, body, and an optional right-hand time."""
    DEFAULT_CSS = """
    Row { height: auto; }
    Row > .glyph { width: 2; }
    Row > .body { width: 1fr; }
    Row > .time { width: auto; padding-left: 2; color: $text-muted; }
    """

    def __init__(self, glyph: str, body: str | Content, *, time: str = "", classes: str = ""):
        super().__init__(classes=classes)
        self.parts = (glyph, body, time)

    def compose(self) -> ComposeResult:
        glyph, body, stamp = self.parts
        yield Static(glyph, classes="glyph", markup=False)
        yield Static(body, classes="body", markup=False)
        if stamp:
            yield Static(stamp, classes="time", markup=False)


class ItemView(Vertical):
    """The widget for one Item. A changed item, mode or expansion recomposes this widget only."""
    DEFAULT_CSS = """
    ItemView { height: auto; }
    ItemView.user, ItemView.queued, ItemView.stale, ItemView.bot, ItemView.day { margin-top: 1; }
    ItemView.user .glyph { color: $secondary; text-style: bold; }
    ItemView.user .body { text-style: bold; }
    ItemView.queued, ItemView.queued .time { color: $text-muted; }
    ItemView.stale .body, ItemView.stale .time { color: $warning; }
    ItemView.bot .glyph { color: $primary; }
    ItemView.note { color: $warning; padding-left: 2; }
    ItemView.day { color: $text-muted; text-align: center; }
    ItemView.work { padding-left: 2; color: $text-muted; }
    ItemView.work .model > .glyph { color: $secondary; }
    ItemView.work .tool > .body { color: $text; }
    ItemView.work .exception { color: $error; }
    ItemView.work:focus { padding-left: 1; border-left: outer $secondary; }  /* a bar, not a background:
                                                                                 ANSI themes have none to spare */
    ItemView .meta { color: $text-muted; padding-left: 2; }
    ItemView.busy { padding-left: 2; color: $warning; }
    """
    item: reactive[Item] = reactive(Item("", ""), recompose=True)
    mode: reactive[str] = reactive("compact", recompose=True)
    expanded: reactive[bool] = reactive(False, recompose=True)

    def __init__(self, item: Item, mode: str, clock: Callable[[], float] = lambda: time.time() * 1000):
        super().__init__(classes=item.kind)
        self.can_focus = item.kind == "work"
        self.clock = clock
        self.set_reactive(ItemView.item, item)
        self.set_reactive(ItemView.mode, mode)

    def watch_item(self, old: Item, new: Item) -> None:
        """A kept key can change kind (queued -> stale): restyle it and update whether it takes focus."""
        if old.kind != new.kind:
            self.remove_class(old.kind)
            self.add_class(new.kind)
            self.can_focus = new.kind == "work"

    def compose(self) -> ComposeResult:
        item = self.item
        self.display = not (self.mode == "hidden" and item.kind == "work")
        if item.kind == "day":
            yield Static(f"── {item.text} ──", markup=False)
        elif item.kind == "work":
            for step in visible_steps(item.steps, full=self.mode == "full" or self.expanded):
                tail = f"  {step.detail}" if step.detail else ""
                body = Content.assemble((step.text, "bold") if step.kind == "tool" else step.text, tail)
                yield Row(STEP_GLYPHS[step.kind], body, classes=step.kind)
            if item.meta and self.mode != "hidden":
                yield Static(item.meta, classes="meta", markup=False)
        elif item.kind == "busy":
            yield Static("", id="spinner", markup=False)
        else:
            body = signal_content(item.text) if item.kind == "bot" else item.text
            mark = {"queued": "queued", "stale": "not sent: too old"}.get(item.kind, item.time)
            yield Row(GLYPHS[item.kind], body, time=mark)
            if item.meta and self.mode != "hidden":
                yield Static(item.meta, classes="meta", markup=False)

    def on_mount(self) -> None:
        if self.item.kind == "busy":
            self.set_interval(0.1, self.spin)
            self.spin()

    def spin(self) -> None:
        elapsed = max(0.0, (self.clock() - self.item.since_ms) / 1000)
        frame = SPINNER[int(elapsed * 10) % len(SPINNER)]
        try:
            spinner = self.query_one("#spinner", Static)
        except NoMatches:  # mid-recompose; the next frame finds it
            return
        spinner.update(f"{frame} {self.item.text} · {elapsed:.0f}s")

    def on_click(self) -> None:
        self.toggle()

    def key_enter(self) -> None:
        self.toggle()

    def toggle(self) -> None:
        if self.item.kind == "work":
            self.expanded = not self.expanded


class Transcript(VerticalScroll):
    """The conversation: keyed ItemViews, pinned to the bottom while the reader is there (anchor),
    left alone once they scroll up."""
    DEFAULT_CSS = "Transcript { height: 1fr; padding: 0 1; }"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.mode = "compact"
        self.clock: Callable[[], float] = lambda: time.time() * 1000

    def on_mount(self) -> None:
        self.anchor()

    def views(self) -> dict[str, ItemView]:
        return {view.item.key: view for view in self.query_children(ItemView)}

    def has_new_below(self) -> bool:
        """Content below the visible part: the status line offers "↓ new below"."""
        return self.scroll_y < self.max_scroll_y

    async def sync(self, items: list[Item], mode: str) -> None:
        """Make the children match `items`: update kept keys in place, mount new ones in order,
        remove the rest. A refresh that changes nothing touches no widget."""
        self.mode = mode
        current = self.views()
        wanted = {item.key for item in items}
        gone = [view for key, view in current.items() if key not in wanted]
        if gone:
            await self.remove_children(gone)
        previous: ItemView | None = None
        for item in items:
            view = current.get(item.key)
            if view is None or view in gone:
                view = ItemView(item, mode, self.clock)
                if previous is not None:
                    await self.mount(view, after=previous)
                elif self.children:
                    await self.mount(view, before=0)
                else:
                    await self.mount(view)
            else:
                view.item, view.mode = item, mode
            previous = view
        # A kept item can change place (a trace linked to its reply later); move only when it did.
        # Only views still here count: the app may be tearing the transcript down mid-sync.
        views = self.views()
        order = [item.key for item in items if item.key in views]
        if list(views) != order:
            for before, key in zip(order, order[1:]):
                self.move_child(views[key], after=views[before])
