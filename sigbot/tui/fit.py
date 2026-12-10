"""Tables that fit their width: the console never scrolls a list sideways. A clipped cell ends in
"…"; the detail pane beside each list always shows the whole text."""
from __future__ import annotations

from textual.widgets import DataTable

# Before a table has a size, a clipped cell keeps this much; the first resize fits it properly.
FALLBACK = 36


def clipped(text: str, width: int = FALLBACK) -> str:
    width = max(width, 1)
    return text if len(text) <= width else text[: width - 1] + "…"


def inner_width(table: DataTable, columns: int) -> int:
    """The cells a table's columns can share without scrolling sideways: its width less each
    column's padding and the vertical scrollbar. 0 before the table is laid out."""
    if not table.size.width:
        return 0
    return table.size.width - 2 * table.cell_padding * columns - table.styles.scrollbar_size_vertical
