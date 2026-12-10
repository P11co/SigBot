"""A logging handler feeding the console's in-app log panel, with exact handler restoration."""
from __future__ import annotations

import logging
from typing import Callable


class PanelHandler(logging.Handler):
    def __init__(self, write: Callable[[str], None]):
        super().__init__()
        self.write = write
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.write(self.format(record))
        except Exception:
            self.handleError(record)


def install_console_logging(write: Callable[[str], None], level: int = logging.INFO):
    """Make the app's panel the only root handler. Returns a restore callback."""
    root = logging.getLogger()
    old_handlers = list(root.handlers)
    old_level = root.level
    for handler in old_handlers:
        root.removeHandler(handler)
    handler = PanelHandler(write)
    root.addHandler(handler)
    root.setLevel(level)

    def restore() -> None:
        if handler in root.handlers:
            root.removeHandler(handler)
        for old in old_handlers:
            if old not in root.handlers:
                root.addHandler(old)
        root.setLevel(old_level)

    return restore
