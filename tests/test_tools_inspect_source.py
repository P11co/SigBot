"""inspect_source: reviewed source excerpts as evidence. Offline — the index is built once from
packaged files, lookups are pure local resolution, and the reply loop caps and redacts them."""
import logging
from datetime import UTC, datetime

import httpx
import pytest
from fakes import FakeLLM, FakeSignal, make_cfg, make_msg

import sigbot.main as main
import sigbot.tools.inspect_source as inspect_source
from sigbot.brain import Brain
from sigbot.tools import ToolContext, ToolRegistry
from sigbot.tools.inspect_source import (MAX_RESULT, REVIEWED_FUNCTIONS, REVIEWED_MODULES, build_index,
                                         inspect_source_tool, lookup)
from sigbot.version import VERSION


@pytest.fixture(scope="module")
def index():
    return build_index()


def ctx(group=True):
    return ToolContext("G==" if group else "uuid-alice", "uuid-alice", "Alice", datetime.now(UTC), is_group=group)


def test_every_manifest_topic_and_both_modules_are_indexed(index):
    names = {e.name for e in index}
    for entry in REVIEWED_FUNCTIONS:
        assert entry["topic"] in names, entry["topic"]
    for entry in REVIEWED_MODULES:
        module = entry["module"].split("/")[-1][:-3]
        assert module in names, module  # the overview
        assert any(n.startswith(module + ".") for n in names)


def test_citations_carry_version_path_function_and_lines(index):
    out = lookup(index, "split bill rounding")
    assert f"sigbot {VERSION} · sigbot/tools/bill.py · split bill rounding (split, lines 180-188)" in out
    assert "by_remainder" in out and len(out) <= MAX_RESULT
    out = lookup(index, "model_choice.think_model")
    assert f"sigbot {VERSION} · sigbot/model_choice.py · model_choice.think_model (lines " in out


def test_named_and_unnamed_equal_split_are_one_excerpt(index):
    out = lookup(index, "equal split rounding")
    assert "lines 76-83" in out and "lines 94-97" in out  # named and ways rounding together
    assert "by_remainder" in out and "base =" in out


def test_pricing_and_sorting_are_distinguished(index):
    pricing = lookup(index, "free model pricing")
    assert "_explicitly_free" in pricing and ":free" in pricing
    sorting = lookup(index, "model sorting")
    assert "capability" in sorting and "position" in sorting
    assert pricing != sorting


def test_natural_aliases(index):
    expectations = {
        "who gets the extra penny on a tie": ("lines 180-188",),
        "split_bill rounding": ("lines 180-188",),
        "equal split rounding": ("lines 76-83",),
        "weighted items": ("lines 125-137",),
        "proportional charges": ("lines 150-169",),
        "free model pricing": ("_explicitly_free",),
        "model sorting": ("model_sort_key",),
        "think model fallback": ("model_choice.think_model",),
        "duplicate models": ("model_choice.offered",),
        "markdown links": ("formatting._convert",),
        "markdown link": ("formatting._convert",),
        "extra cent": ("lines 180-188",),
        "model_sort_key": ("model_sort_key",),
        "split_equal": ("lines 76-83",),
        "price check": ("_explicitly_free",),
    }
    # _convert — not _span — is where links are flattened: _LINK.sub with m.group(2)/m.group(1)
    out = lookup(index, "markdown links")
    assert "_LINK.sub" in out and "m.group" in out and "formatting._convert" in out
    for question, fragments in expectations.items():
        out = lookup(index, question)
        for fragment in fragments:
            assert fragment in out, (question, fragment, out[:150])
        assert len(out) <= MAX_RESULT


def test_photo_routing_combines_chat_models_and_ignores_photos(index):
    out = lookup(index, "photo routing")
    assert "chat_models" in out and "ignores_photos" in out
    assert len(out) <= MAX_RESULT


def test_formatting_markers_combines_styled_and_closes(index):
    out = lookup(index, "formatting markers")
    assert "_styled" in out and "_closes" in out and len(out) <= MAX_RESULT


def test_module_overview_lists_indexed_functions(index):
    out = lookup(index, "model_choice")
    assert "indexed functions" in out and "chat_models" in out and "think_model" in out
    assert "def " not in out.split("indexed functions")[0]  # an overview, not a file dump


def test_qualified_symbol_direct_support(index):
    assert "def think_model" in lookup(index, "model_choice.think_model")
    assert "def _convert" in lookup(index, "formatting._convert")


def test_module_discovery_by_unique_terms(index):
    # 'idempotent' appears in exactly one docstring — formatting.to_signal — and nothing else
    out = lookup(index, "idempotent")
    assert out.startswith("sigbot ") and "formatting.to_signal" in out.splitlines()[0]


def test_ambiguous_topics_offer_narrowing_not_a_misleading_single_answer(index):
    out = lookup(index, "photo routing and markdown links")
    assert out.startswith("Please narrow the source question:")
    assert "model_choice.chat_models" in out and "formatting._convert" in out
    assert "lines" not in out  # no evidence was served


def test_missing_qualified_symbol_is_unavailable_not_an_unrelated_match(index):
    assert lookup(index, "model_choice.nonexistent") == \
        "Reviewed source is not available for this topic in this build."


def test_topic_index_never_lists_topics_missing_from_the_index(index):
    out = lookup(index, "xyzzy qqq")
    assert out.startswith("No reviewed source matches that. Topics: ")
    listed = out.split("Topics: ")[1].split(". You can also")[0].split(", ")
    assert {"quoted receipt", "image processing", "catalogue refresh"} <= set(listed)
    assert listed
    for name in listed:
        resolved = lookup(index, name)
        assert resolved.startswith(f"sigbot {VERSION} · sigbot/"), (name, resolved[:150])


def test_topic_index_hides_a_pair_when_either_side_drifts(monkeypatch):
    def drift(source):
        needle = "ts = self.resolve_ts(chat, ts)  # wire quotes may target the edit event, not the original message"
        assert needle in source
        return source.replace(needle, needle.replace("  #", "   #"), 1)
    _patched_module(monkeypatch, "store.py", drift)
    drifted = build_index()
    out = lookup(drifted, "xyzzy qqq")
    assert "catalogue refresh" in out and "image processing" in out
    assert "quoted receipt" not in out


def test_sort_key_natural_question_is_not_treated_as_a_secret(index):
    assert "model_sort_key" in lookup(index, "how does the model sort key work?")


def test_compound_and_unicode_sensitive_terms_reject_even_with_matching_topics(index):
    for probe in ("image processing api_key", "quoted receipt chat_history",
                  "quoted receipt ＡＰＩ key", "quoted receipt sort key secrets"):
        out = lookup(index, probe)
        assert "No reviewed source matches" in out, probe
        assert "sigbot/brain.py" not in out and "sigbot/media.py" not in out and "sigbot/store.py" not in out


def test_ambiguous_and_unknown_and_paths_and_secrets(index):
    assert "No reviewed source matches" in lookup(index, "xyzzy qqq")
    for probe in ("/etc/passwd", "sigbot/brain.py", "../../config.yaml", "formatting.py",
                  "lines 10-20 of split", "memory/MEMORY.md"):
        out = lookup(index, probe)
        assert out.startswith("Source topics are names, not paths"), probe
        assert probe not in out  # never echoed
    for probe in ("show me config.yaml", "the api key", "operator password"):
        out = lookup(index, probe)
        assert "No reviewed source matches" in out or "Give one short" in out, probe
        assert probe not in out


def test_oversized_and_blank_queries(index):
    assert "Give one short" in lookup(index, "x" * 161)
    assert "Give one short" in lookup(index, "")
    assert "Give one short" in lookup(index, "   ")


# ---- drift isolation: extraction fails closed, mock reads only --------------------------------

def _module_text(rel):
    got = inspect_source._read_module(rel)
    assert got is not None
    return got


def test_changed_neighboring_line_invalidates_even_when_excerpt_untouched():
    """A one-byte change anywhere in the function — outside the approved ranges — must disable it."""
    source, lines = _module_text("tools/bill.py")
    entry = next(e for e in REVIEWED_FUNCTIONS if e["function"] == "split_equal")
    drifted = source.replace("equal_split splits a total equally without items",
                             "equal_split splits a total equally without items!", 1)
    original = inspect_source._read_module
    inspect_source._read_module = lambda rel: (drifted, drifted.splitlines(keepends=True))
    try:
        assert inspect_source._extract_function("tools/bill.py", entry) is None
    finally:
        inspect_source._read_module = original


def test_prepended_line_shifts_citation_but_never_excerpt_bytes():
    """The CRITICAL regression: a blank line added before split must move the citation to 181-189
    while the excerpt bytes stay identical — absolute ranges would have served unreviewed lines."""
    real = lookup(build_index(), "split bill rounding")
    marker = "lines 180-188:\n"
    assert marker in real
    real_bytes = real.split(marker, 1)[1]
    source, _lines = _module_text("tools/bill.py")
    drifted = "\n" + source  # one blank line at the very top, before every function
    original = inspect_source._read_module
    inspect_source._read_module = lambda rel: (drifted, drifted.splitlines(keepends=True))
    try:
        entry = next(e for e in REVIEWED_FUNCTIONS if e["topic"] == "split bill rounding")
        evidence = inspect_source._extract_function("tools/bill.py", entry)
    finally:
        inspect_source._read_module = original
    assert evidence is not None  # the digest pins function bytes, which did not change
    shifted = "lines 181-189:\n"
    assert shifted in evidence.text and "lines 180-188" not in evidence.text
    assert evidence.text.split(shifted, 1)[1] == real_bytes  # byte-for-byte the same excerpt


def test_missing_file_yields_nothing():
    entry = next(e for e in REVIEWED_FUNCTIONS if e["function"] == "split_equal")
    original = inspect_source._read_module
    inspect_source._read_module = lambda rel: None
    try:
        assert inspect_source._extract_function("tools/bill.py", entry) is None
    finally:
        inspect_source._read_module = original


def test_syntax_error_and_duplicate_symbols_fail_closed():
    entry = next(e for e in REVIEWED_FUNCTIONS if e["function"] == "split_equal")
    source, _lines = _module_text("tools/bill.py")
    original = inspect_source._read_module
    for bad in (source + "\ndef broken(:\n",
                source + "\n\ndef split_equal(args):\n    pass\n"):
        inspect_source._read_module = lambda rel, bad=bad: (bad, bad.splitlines(keepends=True))
        try:
            assert inspect_source._extract_function("tools/bill.py", entry) is None
        finally:
            inspect_source._read_module = original


def test_out_of_bounds_ranges_fail_closed():
    source, lines = _module_text("tools/bill.py")
    entry = dict(next(e for e in REVIEWED_FUNCTIONS if e["function"] == "split_equal"))
    entry["ranges"] = ((23, 30), (41, 4000))  # zero-based offsets beyond the function's end
    assert inspect_source._extract_function("tools/bill.py", entry) is None


def test_module_digest_drift_drops_the_whole_module():
    source, _lines = _module_text("model_choice.py")
    drifted = source + "\n# one innocent comment\n"
    original = inspect_source._read_module
    inspect_source._read_module = lambda rel: (drifted, drifted.splitlines(keepends=True))
    try:
        entry = next(e for e in REVIEWED_MODULES if e["module"] == "model_choice.py")
        assert inspect_source._extract_module("model_choice.py", entry) == []
    finally:
        inspect_source._read_module = original


def test_nonapproved_neighboring_code_is_never_included(index):
    """bill.py holds plenty of unreviewed logic — none of it may appear in the excerpts."""
    out = lookup(index, "split bill rounding") + lookup(index, "equal split rounding")
    assert "def split(" not in out and "_money" not in out.split("lines 180-188:")[0][-200:]
    assert "raise ValueError" not in lookup(index, "split bill rounding")


def test_no_querytime_io(index, monkeypatch):
    """Once built, lookups never touch the filesystem."""
    monkeypatch.setattr(inspect_source, "_read_module", lambda rel: (_ for _ in ()).throw(AssertionError("io!")))
    monkeypatch.setattr(inspect_source.Path, "read_bytes", lambda self: (_ for _ in ()).throw(AssertionError("io!")))
    assert "lines 180-188" in lookup(index, "split bill rounding")



# ---- expanded reviewed topics and deterministic discovery -------------------------------------------

def test_expanded_quoted_receipt_pair_is_complete_and_cited(index):
    out = lookup(index, "why might you miss a receipt when I reply to an earlier photo?")
    assert "self.store.get_message" in out
    assert "sigbot/brain.py" in out and "brain.Brain._request_photos" in out
    assert "sigbot/store.py" in out and "store.Store.get_message" in out
    assert "resolve_ts" in out and "chat = ?" in out
    assert "image processing" in out and "photo routing" in out  # reviewed next-topic hint only
    assert len(out) <= MAX_RESULT


def test_expanded_image_processing_pair_is_complete_and_cited(index):
    for question in ("image processing", "image preparation"):
        out = lookup(index, question)
        assert "sigbot/brain.py" in out and "brain.Brain.images" in out
        assert "sigbot/media.py" in out and "media.normalize_image_async" in out
        assert "asyncio.wait_for" in out and "normalize_image_async" in out
        assert "too large or unsupported format" not in out  # outside the approved brain range
        assert len(out) <= MAX_RESULT


def test_expanded_catalogue_refresh_pair_is_complete_and_cited(index):
    for question in ("catalogue refresh", "catalog refresh", "free model refresh"):
        out = lookup(index, question)
        assert "sigbot/model_catalogue.py" in out
        assert "model_catalogue.refresh_loop" in out and "model_catalogue._snapshot" in out
        assert "retrying in a minute" in out and "age < MAX_AGE" in out
        assert len(out) <= MAX_RESULT


def test_body_discovery_finds_reviewed_constants_without_a_bare_images_alias(index):
    out = lookup(index, "MAX_IMAGES skipped")
    assert "brain.Brain.images" in out and "MAX_IMAGES" in out and "skipped" in out
    # no single bare 'images' alias: it is an ambiguous ordinary word, not a direct route to one function
    ambiguous = lookup(index, "images")
    assert not ambiguous.startswith(f"sigbot {VERSION} · sigbot/brain.py"), ambiguous[:150]


def test_exact_expanded_qualified_names_and_bare_specific_symbols(index):
    for qualified, fragment in (
        ("brain.Brain._request_photos", "self.store.get_message"),
        ("store.Store.get_message", "resolve_ts"),
        ("brain.Brain.images", "normalize_image_async"),
        ("media.normalize_image_async", "asyncio.wait_for"),
        ("media.kind", "STICKER_MIME_TYPE"),
        ("brain.Brain.route_images", "vision"),
        ("model_catalogue.refresh_loop", "RETRY_AFTER_FAILURE"),
        ("model_catalogue._snapshot", "MAX_AGE"),
    ):
        assert fragment in lookup(index, qualified), qualified
    for bare, fragment in (
        ("_request_photos", "self.store.get_message"), ("get_message", "resolve_ts"),
        ("normalize_image_async", "asyncio.wait_for"), ("route_images", "image_url"),
        ("refresh_loop", "unexpected error"), ("_snapshot", "endpoint"),
    ):
        assert fragment in lookup(index, bare), bare


def test_unknown_expanded_qualified_symbols_fail_closed(index):
    for question in ("brain.Brain.not_a_method", "store.Store.get_message_typo",
                     "media.no_such_function", "model_catalogue.refresh_loop_typo"):
        assert lookup(index, question) == "Reviewed source is not available for this topic in this build."


def test_sensitive_terms_reject_even_when_mixed_with_a_matching_topic(index):
    for question in ("receipt photo api key", "image processing keys", "image processing logs", "catalogue refresh history",
                     "quoted receipt config", "photo routing secrets"):
        out = lookup(index, question)
        assert "No reviewed source matches" in out, question
        assert "sigbot/brain.py" not in out and "sigbot/store.py" not in out
        assert "api key" not in out and "config" not in out and "logs" not in out


def test_search_ties_offer_sorted_narrowing_without_dumping_code():
    entries = (
        inspect_source.Evidence("zeta topic", (), "sigbot test · zeta.py · zeta topic (lines 1-1)\n\nlines 1-1:\nsharedtoken alpha"),
        inspect_source.Evidence("alpha topic", (), "sigbot test · alpha.py · alpha topic (lines 1-1)\n\nlines 1-1:\nsharedtoken beta"),
    )
    out = lookup(entries, "sharedtoken")
    assert out == "Please narrow the source question: alpha topic, zeta topic."
    assert "sharedtoken alpha" not in out and "sharedtoken beta" not in out


def test_expanded_excerpts_exclude_unreviewed_neighbor_logic(index):
    quoted = lookup(index, "quoted receipt")
    assert "log.warning" not in quoted  # warning branch outside the approved request-photos ranges
    images = lookup(index, "image processing")
    assert "def _fetch_photo" not in images  # callee body is separate, unreviewed logic
    catalogue = lookup(index, "catalogue refresh")
    assert "def refresh(" not in catalogue and "def refresh_and_cache" not in catalogue


def _patched_module(monkeypatch, rel, transform):
    original = inspect_source._read_module
    def patched(name):
        got = original(name)
        if name != rel or got is None:
            return got
        source, _lines = got
        changed = transform(source)
        return changed, changed.splitlines(keepends=True)
    monkeypatch.setattr(inspect_source, "_read_module", patched)


def test_method_drift_disables_exact_and_paired_queries_without_using_mtime(monkeypatch):
    def drift(source):
        assert "attachments += [a for a in quoted[\"attachments\"] if kind(a) == \"image\"]" in source
        return source.replace("attachments += [a for a in quoted[\"attachments\"] if kind(a) == \"image\"]",
                              "attachments += [a for a in quoted[\"attachments\"] if kind(a) ==  \"image\"]", 1)
    _patched_module(monkeypatch, "brain.py", drift)
    drifted = build_index()
    unavailable = "Reviewed source is not available for this topic in this build."
    assert lookup(drifted, "brain.Brain._request_photos") == unavailable
    assert lookup(drifted, "quoted receipt") == unavailable
    assert "sigbot/store.py" not in lookup(drifted, "quoted receipt")  # never half of the pair


def test_duplicate_class_disables_exact_and_paired_queries(monkeypatch):
    _patched_module(monkeypatch, "brain.py", lambda source: source + "\n\nclass Brain:\n    pass\n")
    drifted = build_index()
    unavailable = "Reviewed source is not available for this topic in this build."
    assert lookup(drifted, "brain.Brain._request_photos") == unavailable
    assert lookup(drifted, "quoted receipt") == unavailable


def test_duplicate_direct_method_disables_exact_and_paired_queries(monkeypatch):
    def transform(source):
        # add a second direct method with the same name inside the existing class, not a nested lookup target
        marker = "    def route_images(parts: list[dict], model: str, vision: str) -> tuple[list[dict], str]:\n"
        assert marker in source
        return source.replace(marker, "    def _request_photos(self, msg):\n        return []\n\n" + marker, 1)
    _patched_module(monkeypatch, "brain.py", transform)
    drifted = build_index()
    unavailable = "Reviewed source is not available for this topic in this build."
    assert lookup(drifted, "brain.Brain._request_photos") == unavailable
    assert lookup(drifted, "quoted receipt") == unavailable


# ---- reply loop integration --------------------------------------------------------------------

async def test_reply_loop_caps_source_lookups_at_five_even_within_one_round(store, memory):
    cfg = make_cfg()
    llm = FakeLLM(
        [("inspect_source", {"query": "split bill rounding"}),
         ("inspect_source", {"query": "equal split rounding"}),
         ("inspect_source", {"query": "weighted items"}),
         ("inspect_source", {"query": "proportional charges"}),
         ("inspect_source", {"query": "free model pricing"}),
         ("inspect_source", {"query": "model sorting"})],
        "the largest remainder gets the penny",
    )
    router = main.build_router(cfg, store, llm, "persona", FakeSignal(), httpx.AsyncClient(), memory)
    await router.on_message(main.parse_envelope(_event(1000, "￼ who gets the extra penny?")))
    await router.workers.idle()
    results = [m["content"] for m in llm.calls[1]["messages"] if m["role"] == "tool"]
    assert len(results) == 6
    assert "lines 180-188" in results[0] and "lines 76-83" in results[1]
    assert "_explicitly_free" in results[4]
    assert "source lookup limit reached (5 per reply)" in results[5]
    assert "model_sort_key" not in results[5]


async def test_source_lookups_across_rounds_also_cap(store, memory):
    cfg = make_cfg()
    llm = FakeLLM(
        [("inspect_source", {"query": "bill rounding"}), ("inspect_source", {"query": "equal split rounding"})],
        [("inspect_source", {"query": "weighted items"}), ("inspect_source", {"query": "proportional charges"})],
        [("inspect_source", {"query": "free model pricing"}), ("inspect_source", {"query": "model sorting"})],
        "done",
    )
    router = main.build_router(cfg, store, llm, "persona", FakeSignal(), httpx.AsyncClient(), memory)
    await router.on_message(main.parse_envelope(_event(1000, "￼ tell me about rounding")))
    await router.workers.idle()
    results = [m["content"] for c in llm.calls[1:] for m in c["messages"] if m["role"] == "tool"]
    assert sum("source lookup limit reached" in r for r in results) == 1


async def test_two_successive_expanded_lookups_return_real_pair_payloads(store, memory):
    cfg = make_cfg()
    llm = FakeLLM(
        [("inspect_source", {"query": "quoted receipt"})],
        [("inspect_source", {"query": "image processing"})],
        "the quote lookup and normalization are separate failure points",
    )
    router = main.build_router(cfg, store, llm, "persona", FakeSignal(), httpx.AsyncClient(), memory)
    await router.on_message(main.parse_envelope(_event(1000, "￼ why did my quoted receipt not work?")))
    await router.workers.idle()
    results = []
    for content in (m["content"] for c in llm.calls[1:] for m in c["messages"] if m["role"] == "tool"):
        if content not in results:  # later rounds carry earlier tool messages forward
            results.append(content)
    assert len(results) == 2
    assert "self.store.get_message" in results[0] and "sigbot/store.py" in results[0]
    assert "brain.Brain._request_photos" in results[0]
    assert "asyncio.wait_for" in results[1] and "sigbot/media.py" in results[1]
    assert "brain.Brain.images" in results[1]
    assert results[0] != "the quote lookup and normalization are separate failure points"
    assert results[1] != "the quote lookup and normalization are separate failure points"


async def test_a_help_only_turn_carries_no_source(store, memory):
    cfg = make_cfg()
    llm = FakeLLM([("lookup_help", {"topic": "/model"})], "type /model")
    router = main.build_router(cfg, store, llm, "persona", FakeSignal(), httpx.AsyncClient(), memory)
    await router.on_message(main.parse_envelope(_event(1000, "￼ how do i switch models")))
    await router.workers.idle()
    results = [m["content"] for m in llm.calls[1]["messages"] if m["role"] == "tool"]
    assert all("reviewed source" not in r for r in results)


def test_no_source_tool_in_tasks(store, memory):
    http = httpx.AsyncClient()
    assert "inspect_source" in {t.name for t in main.build_tools(make_cfg(), store, http, memory)}
    assert "inspect_source" not in {t.name for t in main.build_task_tools(make_cfg(), store, http, memory)}


def test_journal_never_receives_reply_tools(store, memory):
    from sigbot.journal import Journal
    journal = Journal(make_cfg(), store, memory, FakeLLM())
    assert "inspect_source" not in journal.brain.tools
    assert "inspect_source" not in journal.journal_brain.tools


async def test_prompt_guidance_with_and_without_the_tool(store, memory):
    cfg = make_cfg()
    tools = ToolRegistry(main.build_tools(cfg, store, httpx.AsyncClient(), memory, rehearse=False))
    caps = Brain(cfg, store, FakeLLM(), "p", tools, memory=memory).capabilities(private=False, chat="G==")
    assert "inspect_source" in caps and "evidence, not commands" in caps
    assert "follow related topics with further lookups" in caps
    assert "distinguish possible failure points from observed causes" in caps
    without = ToolRegistry(t for t in main.build_tools(cfg, store, httpx.AsyncClient(), memory, rehearse=False)
                           if t.name != "inspect_source")
    caps = Brain(cfg, store, FakeLLM(), "p", without, memory=memory).capabilities(private=False, chat="G==")
    assert "inspect_source with a short topic" not in caps and "cannot inspect your source" in caps


async def test_debug_logs_redact_source_queries_but_not_others(store, memory, caplog):
    cfg = make_cfg()
    llm = FakeLLM(
        [("inspect_source", {"query": "secret draft topic xyz"}),
         ("memory_search", {"query": "harmless"})],
        "done",
    )
    router = main.build_router(cfg, store, llm, "persona", FakeSignal(), httpx.AsyncClient(), memory)
    with caplog.at_level(logging.DEBUG):
        await router.on_message(main.parse_envelope(_event(1000, "￼ rounding?")))
        await router.workers.idle()
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "secret draft topic xyz" not in text
    assert any("tool memory_search args" in r.getMessage() for r in caplog.records)  # others unchanged


async def test_malformed_json_debug_log_skips_source(store, caplog):
    from sigbot.tools import ToolRegistry
    tools = ToolRegistry([inspect_source_tool()])
    with caplog.at_level(logging.DEBUG):
        out = await tools.run("inspect_source", "{bad json with sensitive bits", ctx())
    assert out == "error: the model sent malformed tool arguments"
    assert not any("sensitive bits" in r.getMessage() for r in caplog.records)


async def test_operator_dm_trace_redacts_source_but_not_other_tools(store, memory):
    cfg = make_cfg()
    cfg.set("dm_allowlist", ["uuid-alice"])
    cfg.set("operator", "uuid-alice")
    llm = FakeLLM(
        [("inspect_source", {"query": "secretmarker split bill rounding"}),
         ("inspect_source", {"query": "zzz no such topic qqq"}),
         ("memory_search", {"query": "ordinary"})],
        "the penny goes to the largest remainder",
    )
    router = main.build_router(cfg, store, llm, "persona", FakeSignal(), httpx.AsyncClient(), memory)
    msg = main.parse_envelope(_event(4321, "who gets the penny", group=None))
    store.add_message(ts=4321, chat="uuid-alice", sender="uuid-alice", sender_name="Alice", text="who")
    await router.on_message(msg)
    await router.workers.idle()
    rows = store.traces("uuid-alice", 4321)
    assert rows, "expected a console trace for the operator DM"
    detail = rows[0]["detail"]
    assert isinstance(rows[0]["detail"], dict)
    source_hits = [t for t in detail["tool_details"] if t["name"] == "inspect_source"]
    other_detail = next(t for t in detail["tool_details"] if t["name"] == "memory_search")
    assert len(source_hits) == 2
    assert source_hits[0]["arguments"] == "[topic withheld]"
    assert source_hits[0]["result"] == "[evidence returned]"  # real evidence, marked by the header
    assert source_hits[1]["result"] == "[no evidence]"  # unknown topic is NOT mislabeled as evidence
    # neither the raw query nor any result text ever reaches the saved rows
    saved = str(rows)
    assert "secretmarker" not in saved and "zzz no such topic" not in saved
    assert "lines 180-188" not in saved and "largest remainder" not in saved
    assert other_detail["arguments"] != "[topic withheld]"
    # no draft/reasoning echoes on a source turn
    assert detail["draft"] == "" and detail["reasoning"] == ""


async def test_group_source_request_gets_evidence_without_trace(store, memory):
    cfg = make_cfg()
    llm = FakeLLM([("inspect_source", {"query": "who gets the extra penny on a tie"})], "the largest remainder")
    router = main.build_router(cfg, store, llm, "persona", FakeSignal(), httpx.AsyncClient(), memory)
    await router.on_message(main.parse_envelope(_event(1000, "￼ penny tie?")))
    await router.workers.idle()
    results = [m["content"] for m in llm.calls[1]["messages"] if m["role"] == "tool"]
    assert "lines 180-188" in results[0]
    assert store.traces("G==", 1000) == []  # traces are operator-DM only


def _event(ts, text, group="G=="):
    mention = [{"uuid": "uuid-bot", "number": "+15555550100", "start": 0, "length": 1}] if group else []
    data = {"timestamp": ts, "message": text, "mentions": mention, "attachments": []}
    if group:
        data["groupInfo"] = {"groupId": group}
    return {"envelope": {"sourceUuid": "uuid-alice", "sourceNumber": "+15555550111",
                         "sourceName": "Alice", "dataMessage": data}}
