"""Settings tab widgets and interactions."""
from __future__ import annotations

from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.widgets import Button, DataTable, Input, Static, TextArea

from sigbot import settings_view
from sigbot.settings import DEFINITIONS
from sigbot.tui.fit import FALLBACK, clipped, inner_width
from sigbot.tui.style import CELL


def plain_label(label: str) -> str:
    """A group label without its leading emoji: emoji widths vary between terminals."""
    return label.split(" ", 1)[1] if " " in label and not label[0].isalnum() else label


def split_width(table: DataTable, key_width: int) -> tuple[int, int]:
    """Cells for the key and value columns. Keys keep their full width up to three fifths of the
    table; a few long ones must not squeeze every value."""
    inner = inner_width(table, 2)
    if not inner:
        return key_width, FALLBACK
    key_room = min(key_width, inner * 3 // 5)
    return key_room, inner - key_room


class SecretInput(Input):
    """A masked secret field whose contents cannot leave through clipboard actions."""

    def action_cut(self) -> None:
        pass

    def action_copy(self) -> None:
        pass


class SettingsTab(Vertical):
    """Browse, inspect, edit and reset runtime settings. Secrets are masked and edited blind."""

    def __init__(self, app):
        super().__init__(id="settings-root")
        self.app_ref = app
        self.rows: list[str] = []
        self.editing = ""
        self.pending_reset = ""
        self.pending_secret_clear = ""
        self.secret_mode = ""
        self.status_text = ""
        self.laid_out_width = 0  # the table width the values were last clipped for

    def compose(self) -> ComposeResult:
        yield Static("", id="missing-db", markup=False)
        yield Button("create the database now, seeded from this config.yaml", id="create-db")
        yield Input(placeholder="/ filter settings", id="filter")
        with Horizontal(id="settings-main"):
            yield DataTable(id="settings-table")
            with VerticalScroll(id="detail-scroll"):
                yield Static("", id="detail", markup=False)
        yield Input(id="line-editor")
        yield TextArea("", id="editor")
        yield SecretInput(password=True, placeholder="type a secret entry; Enter saves it", id="secret-input")
        yield Input(type="integer", placeholder="entry number; Enter removes it", id="secret-position")
        yield Static("", id="settings-error", markup=False)

    def on_mount(self) -> None:
        for selector, widget_type in (
            ("#line-editor", Input), ("#editor", TextArea),
            ("#secret-input", SecretInput), ("#secret-position", Input),
        ):
            self.query_one(selector, widget_type).display = False
        self.refresh_state()

    @property
    def settings(self):
        return self.app_ref.settings_obj

    def refresh_state(self) -> None:
        missing = not self.app_ref.db_ready
        for selector in ("#missing-db", "#create-db"):
            self.query_one(selector).display = missing
        for selector in ("#filter", "#settings-main"):
            self.query_one(selector).display = not missing
        if missing:
            self.close_editors()
            self.query_one("#missing-db", Static).update(
                "No database exists yet. Creating it now freezes first-run seeding with the current "
                "config.yaml. Alternatively start the bot once, or copy an existing database into place."
            )
        else:
            self.refresh_rows()

    def refresh_rows(self) -> None:
        """Redraw the list for the current filter, keeping the cursor on the setting it was on."""
        if self.settings is None:
            return
        table = self.query_one("#settings-table", DataTable)
        keep = self.selected_key()
        table.clear(columns=True)
        table.cursor_type = "row"
        table.add_column("Key", key="key")
        table.add_column("Value", key="value")
        query = self.query_one("#filter", Input).value
        groups = list(settings_view.filter_groups(settings_view.groups_for(self.settings), query))
        names = [plain_label(group.label) for group in groups]
        key_width = max([len(row.key) for group in groups for row in group.rows] + [len(n) for n in names],
                        default=0)
        key_room, room = split_width(table, key_width)
        self.laid_out_width = table.size.width
        self.rows = []
        for group, name in zip(groups, names):
            for index, row in enumerate(group.rows):
                mark = " ⟳" if row.restart else ""
                value = clipped(row.display, room - len(mark)) + mark
                if index == 0:
                    # A group's name sits on the line above its first setting, so the list reads as
                    # sections while every row is still a setting the cursor can rest on.
                    table.add_row(Text.assemble((clipped(name, key_room), CELL["group"]), "\n",
                                                clipped(row.key, key_room)),
                                  Text("\n" + value), key=row.key, height=2)
                else:
                    table.add_row(Text(clipped(row.key, key_room)), Text(value), key=row.key)
                self.rows.append(row.key)
        if self.rows:
            if keep in self.rows:
                table.move_cursor(row=self.rows.index(keep))
            self.show_detail(self.selected_key())
        else:
            self.query_one("#detail", Static).update("No setting matches this filter. Esc clears it.")
        self.app_ref.refresh_bindings()

    def on_resize(self) -> None:
        # Values are clipped to the table's width, so a new width redraws them, after layout.
        self.call_after_refresh(self.refit)

    def refit(self) -> None:
        if self.app_ref.db_ready and self.query_one("#settings-table", DataTable).size.width != self.laid_out_width:
            self.refresh_rows()

    def selected_key(self) -> str:
        if not self.rows:
            return ""
        row = min(self.query_one("#settings-table", DataTable).cursor_row, len(self.rows) - 1)
        return self.rows[max(row, 0)]

    def show_detail(self, key: str) -> None:
        if not key or self.settings is None:
            return
        detail = settings_view.detail_for(self.settings, key)
        lines = [
            Content.assemble((key, "bold"), (f"  ({detail['kind']})", "$text-muted")),
            Content.assemble(("current  ", "$text-muted"), detail["display"]),
            Content.styled("default" if detail["is_default"] else "changed from the default", "$text-muted"),
            Content(""),
            Content(detail["description"]),
        ]
        if detail["restart"]:
            lines.append(Content.styled("Fully applies after a restart.", "$warning"))
        if detail["secret"]:
            count = settings_view.secret_count(self.settings, key)
            lines.append(Content.styled(f"{count} secret {'entry' if count == 1 else 'entries'}, never shown",
                                        "$text-muted"))
        self.query_one("#detail", Static).update(Content("\n").join(lines))

    def error(self, text: str) -> None:
        self.status_text = text
        self.query_one("#settings-error", Static).update(text)
        self.app_ref.refresh_bindings()

    EDITORS = (("#line-editor", Input), ("#editor", TextArea), ("#secret-input", Input), ("#secret-position", Input))

    def focus_default(self) -> None:
        """Focus the open editor if there is one, otherwise the settings list."""
        if not self.app_ref.db_ready:
            self.query_one("#create-db", Button).focus()
            return
        for selector, widget_type in self.EDITORS:
            widget = self.query_one(selector, widget_type)
            if widget.display:
                widget.focus()
                return
        self.query_one("#settings-table", DataTable).focus()

    def can_cancel(self) -> bool:
        """Whether Esc has anything to undo: an editor, a pending confirmation, a message, a filter,
        or focus that has wandered off the list."""
        if not self.app_ref.db_ready:
            return False
        return bool(
            self.editing or self.secret_mode or self.pending_reset or self.pending_secret_clear
            or self.status_text or self.query_one("#filter", Input).value
            or not self.query_one("#settings-table", DataTable).has_focus
        )

    def cancel(self) -> None:
        """Esc: close the open editor, else clear the filter; either way return to the list."""
        box = self.query_one("#filter", Input)
        if self.editing or self.secret_mode:
            self.close_editors()
        elif box.value:
            box.value = ""
        else:
            self.close_editors()
        self.error("")
        self.focus_default()

    def on_key(self, event: events.Key) -> None:
        if event.key == "down" and self.rows and self.query_one("#filter", Input).has_focus:
            event.stop()
            self.focus_default()

    def close_editors(self) -> None:
        """Hide every editor after clearing it, so a hidden field never retains a secret."""
        self.query_one("#line-editor", Input).value = ""
        self.query_one("#editor", TextArea).text = ""
        self.query_one("#secret-input", SecretInput).value = ""
        self.query_one("#secret-position", Input).value = ""
        for selector, widget_type in (
            ("#line-editor", Input), ("#editor", TextArea),
            ("#secret-input", SecretInput), ("#secret-position", Input),
        ):
            self.query_one(selector, widget_type).display = False
        self.editing = ""
        self.secret_mode = ""
        self.pending_reset = ""
        self.pending_secret_clear = ""

    def uses_text_area(self, key: str) -> bool:
        definition = DEFINITIONS[key]
        return definition.kind in (list, dict) or key == "persona"

    def open_editor(self, key: str | None = None) -> None:
        key = key or self.selected_key()
        if not key or self.settings is None:
            return
        self.close_editors()
        definition = DEFINITIONS[key]
        if definition.kind is bool:
            result = settings_view.write_editor(self.settings, key, "off" if self.settings.get(key) else "on")
            self.error(result.message)
            self.refresh_rows()
            return
        self.editing = key
        if definition.secret:
            self.secret_mode = "append"
            box = self.query_one("#secret-input", SecretInput)
            box.password = True
            box.placeholder = f"add an entry to {key}; Enter saves it"
            box.display = True
            box.focus()
            self.error("secret values are never shown; Enter appends the typed entry")
            return
        if self.uses_text_area(key):
            area = self.query_one("#editor", TextArea)
            area.text = settings_view.editor_text(self.settings, key)
            area.display = True
            area.focus()
        else:
            line = self.query_one("#line-editor", Input)
            line.value = settings_view.editor_text(self.settings, key)
            line.display = True
            line.focus()
        self.error("Ctrl+S saves, Esc cancels" if self.uses_text_area(key) else "Enter or Ctrl+S saves, Esc cancels")

    def save_editor(self) -> None:
        if not self.editing or self.settings is None or self.secret_mode:
            return
        if self.uses_text_area(self.editing):
            text = self.query_one("#editor", TextArea).text
        else:
            text = self.query_one("#line-editor", Input).value
        result = settings_view.write_editor(self.settings, self.editing, text)
        if result.ok:
            self.close_editors()
            self.refresh_rows()
            self.focus_default()
        self.error(result.message)

    def add_secret(self, value: str) -> None:
        if not self.editing or self.settings is None or self.secret_mode != "append":
            return
        result = settings_view.secret_append(self.settings, self.editing, value)
        self.error(result.message)
        if result.ok:
            self.query_one("#secret-input", SecretInput).value = ""
            self.refresh_rows()

    def remove_secret_position(self, raw: str) -> None:
        key = self.editing or self.selected_key()
        if not key or self.settings is None or self.secret_mode != "remove":
            return
        try:
            position = int(raw)
        except ValueError:
            self.error(f"{key}: entry number must be an integer")
            return
        result = settings_view.secret_remove(self.settings, key, position)
        self.error(result.message)
        if result.ok:
            self.query_one("#secret-position", Input).value = ""
            self.refresh_rows()

    def reset_selected(self) -> None:
        key = self.selected_key()
        if not key or self.settings is None:
            return
        if self.pending_reset != key:
            self.pending_reset = key
            self.error(f"press r again to reset {key}")
            return
        self.pending_reset = ""
        self.pending_secret_clear = ""
        result = settings_view.reset_key(self.settings, key)
        self.error(result.message)
        if result.ok:
            self.refresh_rows()

    def open_secret_position(self) -> None:
        key = self.editing if self.editing and DEFINITIONS[self.editing].secret else self.selected_key()
        if key and self.settings is not None and DEFINITIONS[key].secret:
            self.close_editors()
            self.editing = key
            self.secret_mode = "remove"
            box = self.query_one("#secret-position", Input)
            box.placeholder = f"entry number to remove from {key}; Enter removes it"
            box.display = True
            box.focus()
            self.error(f"{key} has {settings_view.secret_count(self.settings, key)} secret entries")

    def clear_secret(self) -> None:
        key = self.selected_key()
        if not key or self.settings is None or not DEFINITIONS[key].secret:
            return
        if self.pending_secret_clear != key:
            self.pending_secret_clear = key
            self.error(f"press c again to clear every secret entry in {key}")
            return
        self.pending_secret_clear = ""
        result = settings_view.secret_clear(self.settings, key)
        self.error(result.message)
        if result.ok:
            self.refresh_rows()

    @on(Input.Changed, "#filter")
    def filter_changed(self) -> None:
        self.refresh_rows()

    @on(Input.Submitted, "#filter")
    def filter_submitted(self) -> None:
        if self.rows:
            self.focus_default()

    @on(Input.Submitted, "#line-editor")
    def line_submitted(self) -> None:
        self.save_editor()

    @on(Input.Submitted, "#secret-input")
    def secret_submitted(self, event: Input.Submitted) -> None:
        self.add_secret(event.value)

    @on(Input.Submitted, "#secret-position")
    def secret_position_submitted(self, event: Input.Submitted) -> None:
        self.remove_secret_position(event.value)

    @on(Button.Pressed, "#create-db")
    def create_database(self) -> None:
        self.app_ref.create_database()
        self.focus_default()
        self.error("database created and seeded from this config.yaml")

    @on(DataTable.RowHighlighted, "#settings-table")
    def highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.row_key and event.row_key.value:
            self.show_detail(str(event.row_key.value))
            self.app_ref.refresh_bindings()

    @on(DataTable.RowSelected, "#settings-table")
    def selected(self) -> None:
        self.open_editor()
