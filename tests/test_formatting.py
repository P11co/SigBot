import pytest

from sigbot.formatting import styled_spans, to_signal

CASES = [
    # well-formed pairs on one line are kept
    ("**bold** and *italic*", "**bold** and *italic*"),
    ("~strike~ ||spoiler|| `mono`", "~strike~ ||spoiler|| `mono`"),
    ("||the butler did it||", "||the butler did it||"),
    ("***both*** and ||**bold spoiler**||", "***both*** and ||**bold spoiler**||"),
    ("**bold with *italic* inside**", "**bold with *italic* inside**"),
    ("*a **b** c*", "*a **b** c*"),
    # strays are escaped (they would pair with the next marker, even lines later)
    ("about ~10 min\nsee you ~ then", "about \\~10 min\nsee you \\~ then"),
    ("2 * 3 * 4 = 24", "2 \\* 3 \\* 4 = 24"),
    ("2*3*4", "2\\*3\\*4"),
    ("a | b", "a \\| b"),
    ("a || b", "a \\|\\| b"),
    ("|| spaced ||", "\\|\\| spaced \\|\\|"),
    ("** not bold **", "\\*\\* not bold \\*\\*"),
    ("**unclosed bold", "\\*\\*unclosed bold"),
    ("**a\nb**", "\\*\\*a\nb\\*\\*"),  # pairs never span lines
    ("* item one\n* item two", "\\* item one\n\\* item two"),
    ("https://example.com/~user/a_b", "https://example.com/\\~user/a_b"),
    # already escaped: left alone; other backslashes too
    ("already \\*escaped\\* and \\~", "already \\*escaped\\* and \\~"),
    ("C:\\Users\\me", "C:\\Users\\me"),
    # Markdown Signal doesn't have
    ("# Plan\n## **Steps**", "**Plan**\n**Steps**"),
    ("#1 priority", "#1 priority"),
    ("see [the docs](https://example.com/x)", "see the docs (https://example.com/x)"),
    ("[https://a.com](https://a.com)", "https://a.com"),
    ("__important__ but not __init__.py", "**important** but not __init__.py"),
    ("~~old~~ new", "~old~ new"),
    ("snake_case stays", "snake_case stays"),
    # monospace
    ("```print(1)```", "```print(1)```"),
    ("```python\nx = 1\n```", "x = 1"),
    ("`a*b` and `[x](y)`", "`a\\*b` and `[x](y)`"),
    # Korean (particles right after a marker), emoji
    ("오늘 **정말** 재밌었어 😂 ~취소~ 내일 봐요 🙏", "오늘 **정말** 재밌었어 😂 ~취소~ 내일 봐요 🙏"),
    ("**내일**은 *진짜*요", "**내일**은 *진짜*요"),
    ("안녕~ 고마워~", "안녕\\~ 고마워\\~"),
    ("안녕~고마워~ 😊 a*b", "안녕\\~고마워\\~ 😊 a\\*b"),
    ("plain text, nothing to do", "plain text, nothing to do"),
    ("", ""),
]


@pytest.mark.parametrize(("text", "expected"), CASES)
def test_to_signal(text, expected):
    assert to_signal(text) == expected


@pytest.mark.parametrize("text", [c[0] for c in CASES])
def test_to_signal_is_idempotent(text):
    once = to_signal(text)
    assert to_signal(once) == once


@pytest.mark.parametrize("source, shown, spans", [
    ("**bold** and *it*", "bold and it", [(0, 4, "**"), (9, 11, "*")]),
    ("**a *b* c**", "a b c", [(2, 3, "*"), (0, 5, "**")]),
    ("2*3*4", "2*3*4", []),
    ("`a*b`", "a*b", [(0, 3, "`")]),
    ("||secret|| ~gone~", "secret gone", [(0, 6, "||"), (7, 11, "~")]),
    ("# Heading", "Heading", [(0, 7, "**")]),
    ("plain [x] text", "plain [x] text", []),
    ("Friday **dentist at 10:30**\n- 18:00", "Friday dentist at 10:30\n- 18:00", [(7, 23, "**")]),
])
def test_styled_spans_is_what_signal_shows(source, shown, spans):
    assert styled_spans(source) == (shown, spans)
