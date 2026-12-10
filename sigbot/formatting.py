"""Turn the model's Markdown-ish text into Signal styled text (signal-cli-rest-api text_mode "styled").

Signal has five styles: **bold**, *italic*, ~strike~, ||spoiler||, `monospace`. Any other `*`, `~`,
`|` or backtick is dangerous: unescaped, it pairs with the next one anywhere in the message (even lines
later) or is swallowed. So only well-formed pairs on one line are kept and every other marker is
escaped with one backslash. See docs/signal-formatting.md.
"""
from __future__ import annotations

import re

SPECIAL = "*~|`"
# Tried in this order at each marker character.
MARKERS = ("```", "`", "||", "**", "*", "~")

_FENCE = re.compile(r"^\s*```[\w+-]*\s*$")  # a code-block fence line on its own
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)(?:\s+#+)?\s*$")
_CODE = re.compile(r"(```.+?```|`[^`]+`)")
_LINK = re.compile(r"\[([^\]\n]*)\]\(([^)\s]+)\)")
_UNDERSCORE_BOLD = re.compile(r"(?<![\w\\])__(?=[^\s_])(.+?)(?<=[^\s_])__(?!\w|\.\w)")  # not __init__.py
_DOUBLE_TILDE = re.compile(r"(?<!~)~~(?=[^\s~])(.+?)(?<=[^\s~])~~(?!~)")


def to_signal(text: str) -> str:
    """Safe styled text for Signal; idempotent (formatting its own output changes nothing)."""
    return "\n".join(_line(line) for line in text.split("\n") if not _FENCE.match(line))


def _line(line: str) -> str:
    if m := _HEADING.match(line):
        title = m.group(1)
        if len(title) > 4 and title.startswith("**") and title.endswith("**"):
            title = title[2:-2]
        line = f"**{title}**"
    # Markdown conversions, outside monospace spans only
    line = "".join(_convert(p) if i % 2 == 0 else p for i, p in enumerate(_CODE.split(line)))
    return _styled(line)


def _convert(s: str) -> str:
    s = _LINK.sub(lambda m: m.group(2) if m.group(1).strip() in ("", m.group(2)) else f"{m.group(1)} ({m.group(2)})", s)
    s = _UNDERSCORE_BOLD.sub(r"**\1**", s)
    return _DOUBLE_TILDE.sub(r"~\1~", s)


def _ascii_alnum(c: str) -> bool:
    return c.isascii() and c.isalnum()


def _styled(s: str) -> str:
    """Keep well-formed pairs (formatting their content recursively), escape every other marker."""
    out = []
    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c == "\\" and i + 1 < n and s[i + 1] in SPECIAL:  # already escaped
            out.append(s[i:i + 2])
            i += 2
            continue
        if c not in SPECIAL:
            out.append(c)
            i += 1
            continue
        span = _span(s, i)
        if span is None:
            out.append("\\" + c)
            i += 1
            continue
        marker, end = span
        inner = s[i + len(marker):end]
        out.append(marker + (_escape(inner) if marker[0] == "`" else _styled(inner)) + marker)
        i = end + len(marker)
    return "".join(out)


def _span(s: str, i: int) -> tuple[str, int] | None:
    """(marker, index of the closing marker) for a well-formed pair opening at s[i], or None:
    the opening marker is followed by a non-space, the closing one preceded by a non-space,
    and the content is not empty."""
    n = len(s)
    for marker in MARKERS:
        if not s.startswith(marker, i):
            continue
        size = len(marker)
        k = i + size  # content start
        if k >= n or s[k].isspace():
            return None
        if marker in ("*", "~", "`", "||") and s[k] == marker[0]:
            return None  # e.g. a "**" that didn't pair: don't read it as two singles
        if marker in ("*", "~") and i > 0 and (s[i - 1].isalnum() or s[i - 1] == "_"):
            return None  # 2*3, a~b: not formatting
        j = k + 1
        while j < n:
            if s[j] == "\\" and marker[0] != "`":
                j += 2
                continue
            if s.startswith(marker, j) and not s[j - 1].isspace() and _closes(s, j, marker):
                return marker, j
            j += 1
        return None
    return None


def _closes(s: str, j: int, marker: str) -> bool:
    after = s[j + len(marker)] if j + len(marker) < len(s) else ""
    if marker == "**":
        return after != "*"  # close at the end of a run: ***x*** is **(*x*)**
    if marker == "*":
        return s[j - 1] != "*" and after != "*" and not _ascii_alnum(after)
    if marker == "~":
        return not _ascii_alnum(after)
    if marker == "||":
        return after != "|"
    return True


def _escape(s: str) -> str:
    """Escape every marker (monospace content has no nested styles)."""
    out = []
    i = 0
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s) and s[i + 1] in SPECIAL:
            out.append(s[i:i + 2])
            i += 2
            continue
        out.append("\\" + s[i] if s[i] in SPECIAL else s[i])
        i += 1
    return "".join(out)


def styled_spans(text: str) -> tuple[str, list[tuple[int, int, str]]]:
    """What Signal shows for `text`: (the visible characters, [(start, end, marker)]).

    Reads to_signal's output the way signal-cli's "styled" mode does: a well-formed pair styles its
    content, a backslash before a marker shows the marker itself. Offsets index the visible text;
    nested pairs give nested spans, inner first. The terminal console uses this to draw a reply as
    the phone does."""
    out: list[str] = []  # one visible character per entry, so len(out) is the current offset
    spans: list[tuple[int, int, str]] = []
    _visible(to_signal(text), out, spans)
    return "".join(out), spans


def _visible(s: str, out: list[str], spans: list[tuple[int, int, str]]) -> None:
    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c == "\\" and i + 1 < n and s[i + 1] in SPECIAL:
            out.append(s[i + 1])
            i += 2
            continue
        span = _span(s, i) if c in SPECIAL else None
        if span is None:
            out.append(c)
            i += 1
            continue
        marker, end = span
        inner = s[i + len(marker):end]
        start = len(out)
        if marker[0] == "`":  # monospace: no nested styles; escapes still show their marker
            _visible_plain(inner, out)
        else:
            _visible(inner, out, spans)
        spans.append((start, len(out), marker))
        i = end + len(marker)


def _visible_plain(s: str, out: list[str]) -> None:
    i = 0
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s) and s[i + 1] in SPECIAL:
            out.append(s[i + 1])
            i += 2
        else:
            out.append(s[i])
            i += 1
