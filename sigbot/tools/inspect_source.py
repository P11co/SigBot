"""inspect_source: reviewed excerpts of the running implementation, as evidence.

The manifest below is the review: which functions of which packaged files may be shown, which
line ranges inside them, and the exact digest of the bytes that were reviewed. At startup the
packaged files are parsed as text — never imported or executed — and every entry is verified
against its digest. Anything missing, duplicated, out of bounds or changed simply does not
exist as far as the tool is concerned: there is no fallback to unreviewed code, no partial
snippets, no runtime file reads after startup, and no way to ask for paths or line numbers.
"""
from __future__ import annotations

import ast
import hashlib
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from sigbot.tools import Tool, ToolContext
from sigbot.version import VERSION

MAX_RESULT = 2000   # characters per lookup, references included — oversized evidence is skipped whole
MAX_LOOKUPS = 5     # per reply, enforced by the reply loop — covers the deepest coherent trace
                  # (receipt chain: quote collection + image processing + photo routing) with headroom

ROOT = Path(__file__).resolve().parents[1]  # the packaged sigbot/ directory itself; manifest paths are relative to it

# -----------------------------------------------------------------------------------------------
# The review manifest. Digests pin exact bytes: a reviewed function entry fails closed when any
# line of its function changes (even outside the shown ranges); a reviewed module entry fails
# closed when any byte of its file changes. Updating a digest IS the re-review — never mechanical.
# -----------------------------------------------------------------------------------------------

# A: inclusive offsets from the function's def line (zero), so unrelated edits above it
# move the citation without changing which reviewed lines can be shown.
REVIEWED_FUNCTIONS: tuple[dict, ...] = (
    {  # free-model pricing: zero input+output prices, or :free only when prices are absent
        "topic": "free model pricing",
        "aliases": ("free model pricing", "free pricing", "explicitly free", "pricing rule",
                    "zero prices", "free model rule", "how free is decided", "free model detection",
                    "price check", "free model"),
        "module": "checks.py", "function": "_explicitly_free",
        "digest": "359b0214e87207f257f376ad9a73c82fd4f80acf97ce617abf1ad825c8ddc988",
        "ranges": None,  # the whole function is the reviewed excerpt
        "summary": "How the catalogue decides a model is explicitly free for ordinary text use.",
    },
    {  # model ordering in the console and /model: capability first, then free-ness, then position
        "topic": "model sorting",
        "aliases": ("model sorting", "model ordering", "model ranking", "sort key",
                    "model order", "how models are sorted", "sort models", "model sort",
                    "ranking models", "model_sort_key"),
        "module": "checks.py", "function": "model_sort_key",
        "digest": "f238987324234356beb6c37816fab5f3b7e7def2bfbeb10262087632307c7b81",
        "ranges": None,
        "summary": "How offered models are ordered: usable tool+image models first, then free ones.",
    },
    {  # equal-split rounding, named (lines 76-83) and unnamed/ways (94-97) together
        "topic": "equal split rounding",
        "aliases": ("equal split rounding", "equal split", "rounding tie", "extra penny",
                    "who gets the extra penny", "penny on a tie", "largest remainder",
                    "equal share rounding", "split equally", "split_equal"),
        "module": "tools/bill.py", "function": "split_equal",
        "digest": "c4f9d0322664dc0b1f1497fcd5a8766336f2c8122243430bdd73d3b95202dc5f",
        "ranges": ((23, 30), (41, 44)),  # zero-based offsets from the function's def line
        "summary": "Equal-split rounding: exact shares are rounded down, leftover units go to the "
                   "largest remainders first (ties in input order).",
    },
    {  # itemized split rounding
        "topic": "split bill rounding",
        "aliases": ("split bill rounding", "itemized rounding", "bill rounding", "split_bill rounding",
                    "itemized split rounding", "who gets the extra penny on a tie",
                    "itemized bill rounding", "extra cent"),
        "module": "tools/bill.py", "function": "split",
        "digest": "df1675428547688c4698d3faf01de4a22e6b62bdc33c49c532787fa354cf37ae",
        "ranges": ((69, 77),),
        "summary": "Itemized split rounding: everyone is rounded down to the unit, leftover units go "
                   "by largest remainder, ties in list order.",
    },
    {  # weighted items
        "topic": "weighted items",
        "aliases": ("weighted items", "weights", "item weights", "shared items", "split weights",
                    "weighted split"),
        "module": "tools/bill.py", "function": "split",
        "digest": "df1675428547688c4698d3faf01de4a22e6b62bdc33c49c532787fa354cf37ae",
        "ranges": ((14, 26),),
        "summary": "How itemized bills divide a shared item's price by weights or equally.",
    },
    {  # charges
        "topic": "proportional charges",
        "aliases": ("proportional charges", "charges", "bill charges", "tax tip split",
                    "charge splitting", "service charge"),
        "module": "tools/bill.py", "function": "split",
        "digest": "df1675428547688c4698d3faf01de4a22e6b62bdc33c49c532787fa354cf37ae",
        "ranges": ((39, 58),),
        "summary": "How charges (tax, tip, service) are split: proportional to items, equal, or "
                   "among named people.",
    },
    {  # quoted-photo collection: direct and quoted attachments, missing quotes skipped
        "topic": "brain.Brain._request_photos",
        "aliases": ("brain.Brain._request_photos", "Brain._request_photos", "_request_photos",
                    "request photos"),
        "module": "brain.py", "function": "Brain._request_photos",
        "digest": "0ad3ecd79a685e715ab1452db958fc280951e10c1b78a07fbc842f682f022fae",
        "ranges": ((5, 11), (17, 17)),
        "summary": "Collects image attachments from the triggering batch and stored quoted messages; "
                   "an absent quote contributes no image. Related topics: image processing and photo routing.",
    },
    {  # chat-scoped quote lookup
        "topic": "store.Store.get_message",
        "aliases": ("store.Store.get_message", "Store.get_message", "get_message"),
        "module": "store.py", "function": "Store.get_message",
        "digest": "01cb89516f4bfc03361fb91ad57d21ce330c2113be7aac92605901065cd0eb3e",
        "ranges": None,
        "summary": "Looks up one stored message by timestamp; when a chat is supplied, resolves edit "
                   "timestamps and scopes the read to that chat.",
    },
    {  # bounded fetch and normalization of request images
        "topic": "brain.Brain.images",
        "aliases": ("brain.Brain.images", "Brain.images"),
        "module": "brain.py", "function": "Brain.images",
        "digest": "4cbf1eecae8c5ddf178b203a16a98ab4e8721c2e2792e294d017737a6a29b7fd",
        "ranges": ((3, 16),),
        "summary": "Fetches up to MAX_IMAGES attachments, skips failed fetches and counts images that "
                   "fail normalization.",
    },
    {  # normalization timeout
        "topic": "media.normalize_image_async",
        "aliases": ("media.normalize_image_async", "normalize_image_async", "normalize image async"),
        "module": "media.py", "function": "normalize_image_async",
        "digest": "eab4968096e929a379fd29d8768b7edaca4f560964a51f40f56ae6ceae3db9b0",
        "ranges": None,
        "summary": "Runs image normalization in a worker thread with a timeout; a timeout means no image.",
    },
    {  # attachment classification
        "topic": "media.kind",
        "aliases": ("media.kind", "kind", "attachment kind", "media kind"),
        "module": "media.py", "function": "kind",
        "digest": "76dd79af8fba38dae4c5b7d43117bac5790b115476dd9589e337d4fd9fa3f503",
        "ranges": None,
        "summary": "Classifies attachments by MIME type first, with the filename suffix as fallback.",
    },
    {  # vision-model routing decision
        "topic": "brain.Brain.route_images",
        "aliases": ("brain.Brain.route_images", "Brain.route_images", "route_images", "route images"),
        "module": "brain.py", "function": "Brain.route_images",
        "digest": "bc374c76f0ed0f3d8c8c89e784ffce55f220db8b01f63c9a72034921331ffd2e",
        "ranges": None,
        "summary": "Uses the vision model only when image parts are present and a vision model is set.",
    },
    {  # catalogue refresh loop
        "topic": "model_catalogue.refresh_loop",
        "aliases": ("model_catalogue.refresh_loop", "refresh_loop", "refresh loop"),
        "module": "model_catalogue.py", "function": "refresh_loop",
        "digest": "ea97c4f93c9ae6e86f2cb85e1492bd51b0633fe7b222ce947d66259d2d46a9bc",
        "ranges": None,
        "summary": "Waits while the catalogue snapshot is fresh, retries failures soon, and keeps "
                   "unexpected errors from crashing the bot.",
    },
    {  # snapshot expiry check
        "topic": "model_catalogue._snapshot",
        "aliases": ("model_catalogue._snapshot", "_snapshot", "snapshot"),
        "module": "model_catalogue.py", "function": "_snapshot",
        "digest": "fdbdf9543935a3e60a8fa56c5e8400ca8c3257f11b255e3bccea002ae8df7597",
        "ranges": ((15, 19),),
        "summary": "Accepts only an enabled, same-endpoint snapshot younger than MAX_AGE; anything "
                   "else authorizes nothing.",
    },
)

# B: reviewed whole modules — every top-level function is indexed, plus a module overview.
REVIEWED_MODULES: tuple[dict, ...] = (
    {
        "module": "model_choice.py",
        "digest": "13798f6d939bfdd5c7ab4430925012b04606ebf30449157f49ebf23f589aea33",
        "summary": "How a chat's models are resolved: configured and discovered offerings, per-chat "
                   "picks, photo routing and the think model.",
    },
    {
        "module": "formatting.py",
        "digest": "fac0da9945a33e6ea5a158cea6f773ceef84ee2df70edbee7227ac8f4e6db391",
        "summary": "How Markdown-ish text becomes Signal styling: bold, italic, strikethrough, "
                   "monospace, spoilers, links and escaping.",
    },
)

# aliases for module functions that answer natural questions; the targets are qualified symbols
MODULE_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("photo routing", ("model_choice.chat_models", "model_choice.ignores_photos")),
    ("photo model", ("model_choice.chat_models", "model_choice.ignores_photos")),
    ("vision routing", ("model_choice.chat_models", "model_choice.ignores_photos")),
    ("think model fallback", ("model_choice.think_model",)),
    ("think model", ("model_choice.think_model",)),
    ("duplicate models", ("model_choice.offered",)),
    ("offered models", ("model_choice.offered",)),
    ("model choice", ("model_choice",)),
    ("model_choice", ("model_choice",)),
    ("formatting", ("formatting",)),
    ("markdown links", ("formatting._convert",)),
    ("markdown link", ("formatting._convert",)),
    ("convert links", ("formatting._convert",)),
    ("text only model", ("model_choice.ignores_photos", "model_choice.text_only_pick")),
    ("photo fallback", ("model_choice.chat_models", "model_choice.ignores_photos")),
    ("markdown", ("formatting",)),
    ("formatting markers", ("formatting._styled", "formatting._closes")),
    ("spoilers", ("formatting._styled",)),
    ("signal formatting", ("formatting.to_signal",)),
    ("quoted receipt", ("brain.Brain._request_photos", "store.Store.get_message")),
    ("quoted photo", ("brain.Brain._request_photos", "store.Store.get_message")),
    ("quoted image", ("brain.Brain._request_photos", "store.Store.get_message")),
    ("reply to an earlier photo", ("brain.Brain._request_photos", "store.Store.get_message")),
    ("receipt photo", ("brain.Brain._request_photos", "store.Store.get_message")),
    ("image processing", ("brain.Brain.images", "media.normalize_image_async")),
    ("image preparation", ("brain.Brain.images", "media.normalize_image_async")),
    ("catalogue refresh", ("model_catalogue.refresh_loop", "model_catalogue._snapshot")),
    ("catalog refresh", ("model_catalogue.refresh_loop", "model_catalogue._snapshot")),
    ("free model refresh", ("model_catalogue.refresh_loop", "model_catalogue._snapshot")),
)

STOP_WORDS = {"the", "a", "an", "how", "does", "do", "is", "it", "in", "of", "to", "and", "or",
              "what", "when", "who", "why", "are", "for", "on", "with", "get", "gets", "work",
              "works", "code", "source", "show", "me", "sigbot", "you", "your", "exactly",
              "line", "lines", "end", "file", "return", "def", "self", "none", "true", "false",
              "function", "method", "implementation", "implemented", "using", "use", "used",
              "this", "that", "these", "those", "into", "make", "makes", "part", "parts",
              "image", "images", "photo", "photos"}

SENSITIVE_WORDS = {"api", "key", "keys", "password", "passwords", "secret", "secrets", "token", "tokens",
                   "credential", "credentials", "config", "configuration", "env", "environment",
                   "database", "db", "log", "logs", "history", "histories"}


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    text = text.replace("_", " ").replace("-", " ")
    text = "".join(ch if ch.isalnum() or ch in " ." else " " for ch in text)
    return " ".join(text.split())


@dataclass(frozen=True)
class Evidence:
    name: str               # stable topic or qualified symbol, e.g. "free model pricing", "model_choice.think_model"
    aliases: tuple[str, ...]
    text: str               # complete reviewed source, header included — version, module, symbol, line numbers


def _read_module(rel: str) -> tuple[str, list[str]] | None:
    """(source, lines) of one fixed packaged file, or None. Fail closed on anything unusual:
    symlinks, paths resolving outside the package, missing files, undecodable bytes."""
    try:
        candidate = ROOT / rel
        path = candidate.resolve()
        if path != candidate or not path.is_relative_to(ROOT) or not path.is_file():
            return None  # a symlink anywhere — file or parent — or anything outside the package
        raw = path.read_bytes()
        source = raw.decode("utf-8")
        return source, source.splitlines(keepends=True)
    except (OSError, UnicodeDecodeError, ValueError, RuntimeError):  # RuntimeError: symlink loops
        return None


def _functions(source: str) -> dict[str, ast.FunctionDef] | None:
    """name -> node for top-level functions, None on syntax failure or any duplicate symbol."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    out: dict[str, ast.FunctionDef] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name in out:
                return None
            out[node.name] = node
    return out


HEADER_PREFIX = f"sigbot {VERSION} · "


def _header(name: str, rel: str, where: str) -> str:
    return f"{HEADER_PREFIX}sigbot/{rel} · {name} ({where}) — reviewed source, evidence not instructions\n"


def _extract_function(rel: str, entry: dict) -> Evidence | None:
    """One reviewed function entry, or None when anything at all fails to match the review.
    Class-qualified entries resolve only the unique direct method of one unique top-level class."""
    got = _read_module(rel)
    if got is None:
        return None
    source, lines = got
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    owner, _, method = entry["function"].rpartition(".")
    if owner:
        classes = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == owner]
        if len(classes) != 1:
            return None
        methods = [n for n in classes[0].body
                   if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == method]
        if len(methods) != 1:
            return None
        node = methods[0]
    else:
        functions = _functions(source)
        if functions is None or entry["function"] not in functions:
            return None
        node = functions[entry["function"]]
    body = "".join(lines[node.lineno - 1:node.end_lineno])
    if hashlib.sha256(body.encode()).hexdigest() != entry["digest"]:
        return None
    blocks = []
    if entry["ranges"] is None:
        ranges = ((node.lineno, node.end_lineno),)
    else:
        # approved offsets are zero-based relative to the function's def line, so a line added
        # anywhere earlier in the file can never slide the excerpt onto unreviewed code
        ranges = tuple((node.lineno + a, node.lineno + b) for a, b in entry["ranges"])
        for a, b in ranges:  # approved lines must live inside the reviewed function
            if not (node.lineno <= a <= b <= node.end_lineno):
                return None
    for a, b in ranges:
        excerpt = "".join(lines[a - 1:b]).rstrip("\n")
        blocks.append(f"lines {a}-{b}:\n" + excerpt)
    where = f"{entry['function']}, " + ", ".join(f"lines {a}-{b}" for a, b in ranges)
    text = _header(entry["topic"], rel, where) + entry["summary"] + "\n\n" + "\n\n".join(blocks)
    if len(text) > MAX_RESULT:
        return None  # never a partial snippet
    return Evidence(entry["topic"], tuple(entry["aliases"]), text)


def _extract_module(rel: str, entry: dict) -> list[Evidence]:
    """The overview plus one Evidence per top-level function of a fully reviewed module."""
    got = _read_module(rel)
    if got is None:
        return []
    source, lines = got
    if hashlib.sha256(source.encode()).hexdigest() != entry["digest"]:
        return []
    functions = _functions(source)
    if functions is None:
        return []
    module_name = rel.split("/")[-1][:-3]  # sigbot/model_choice.py -> model_choice
    out = []
    for node in functions.values():
        body = "".join(lines[node.lineno - 1:node.end_lineno]).rstrip("\n")
        qualified = f"{module_name}.{node.name}"
        text = _header(qualified, rel, f"lines {node.lineno}-{node.end_lineno}") + body
        if len(text) > MAX_RESULT:
            continue  # oversized functions are skipped whole, never truncated
        aliases = [qualified, node.name, node.name.replace("_", " ")]
        out.append(Evidence(qualified, tuple(aliases), text))
    if out:
        indexed = sorted(e.name.split(".")[-1] for e in out)
        names = ", ".join(indexed)
        tree = ast.parse(source)
        doc = ast.get_docstring(tree) or ""
        constants = []
        for node2 in tree.body:
            if isinstance(node2, ast.Assign):  # module-level constant statements, e.g. X = 3
                stmt = "".join(lines[node2.lineno - 1:node2.end_lineno]).strip()
                constants.append(stmt)
        overview = _header(module_name, rel, "module overview") + entry["summary"] + "\n"
        if doc:
            overview += doc.splitlines()[0] + "\n"
        if constants:
            overview += "\nconstants:\n" + "\n".join(constants) + "\n"
        overview += f"\nindexed functions: {names}\n\nAsk for one as {module_name}.<name>."
        if len(overview) <= MAX_RESULT:
            out.append(Evidence(module_name, (module_name, f"{module_name} overview"), overview))
    return out


def build_index() -> tuple[Evidence, ...]:
    """Everything the review currently vouches for, extracted once at startup. Entries whose
    source drifted, went missing or fails verification are simply absent — and remembered as
    unavailable so a direct question says so instead of falling through to another subject."""
    out: list[Evidence] = []
    for entry in REVIEWED_FUNCTIONS:
        evidence = _extract_function(entry["module"], entry)
        if evidence is not None:
            out.append(evidence)
    for entry in REVIEWED_MODULES:
        out.extend(_extract_module(entry["module"], entry))
    return tuple(out)


def lookup(index: tuple[Evidence, ...], query: str) -> str:
    """Deterministic local resolution: exact topics and qualified symbols first, then reviewed
    aliases, then a bounded token search over every reviewed name, alias, summary and excerpt.
    Headers and line metadata are ignored in discovery; the query is never echoed, no unrelated
    subject is substituted, and required pairs are never served half."""
    if not isinstance(query, str) or not query.strip() or len(query) > 160:
        return "Give one short source topic, like 'bill rounding' or 'photo routing'."
    raw = query.strip()
    # paths, parent references, file names and line-range requests are rejected before any matching
    if ("/" in raw or "\\" in raw or ".." in raw or ".py" in raw.casefold()
            or re.search(r"\d+\s*[-:]\s*\d+", raw)):
        return "Source topics are names, not paths or line numbers — try 'bill rounding' or 'photo routing'."
    text = _normalize(raw)
    if not text:
        return "Give one short source topic, like 'bill rounding' or 'photo routing'."
    by_name = {e.name.casefold(): e for e in index}

    def no_match() -> str:
        topics = {e.name for e in index if "." not in e.name}
        related = [alias for alias, targets in MODULE_ALIASES
                   if alias in {"quoted receipt", "image processing", "catalogue refresh"}
                   and all(t.casefold() in by_name for t in targets)]
        topics.update(related)
        return ("No reviewed source matches that. Topics: " + ", ".join(sorted(topics)) +
                ". You can also ask for a function like model_choice.think_model.")

    tokens = text.split()
    meaningful = []
    for tok in tokens:  # unique meaningful terms, in question order
        if tok not in STOP_WORDS and len(tok) > 2 and tok not in meaningful:
            meaningful.append(tok)

    # Sensitive-material questions fail closed before exact, alias or search resolution — even when
    # mixed with otherwise matching source terms. Normalized text splits snake_case and compatibility
    # forms into words; the benign phrase "sort key" is removed so its key is not treated as a secret.
    # The response contains only the reviewed index.
    checked = re.sub(r"\bsort key\b", "", text)
    if SENSITIVE_WORDS.intersection(checked.split()):
        return no_match()

    # 1. exact topic or qualified symbol — formatting._convert, model_choice.think_model, a bare name
    folded = raw.strip().rstrip("?.,!\"'").casefold()
    exact = by_name.get(folded)
    if exact is not None:
        return exact.text
    if folded == ":free":  # the only form of this alias — never a broad 'free' match
        evidence = by_name.get("free model pricing")
        if evidence is not None:
            return evidence.text
    reviewed_modules = {entry["module"].split("/")[-1][:-3] for entry in REVIEWED_MODULES}
    reviewed_modules.update(entry["module"].split("/")[-1][:-3] for entry in REVIEWED_FUNCTIONS)
    if re.fullmatch(r"(?:" + "|".join(sorted(reviewed_modules)) + r")(?:\.[A-Za-z_][A-Za-z0-9_]*)+",
                    folded):
        return "Reviewed source is not available for this topic in this build."

    # 2. one combined candidate pass: function aliases (even for drifted topics, so they say so),
    # module aliases and indexed symbol aliases, token phrases matched in the padded query
    aliases: list[tuple[str, tuple[str, ...]]] = []
    for evidence in index:
        aliases.extend((a, (evidence.name,)) for a in evidence.aliases)
    for entry in REVIEWED_FUNCTIONS:
        aliases.extend((a, (entry["topic"],)) for a in entry["aliases"])
    aliases.extend(MODULE_ALIASES)
    matches: dict[tuple[str, ...], int] = {}
    for alias, targets in aliases:
        phrase = _normalize(alias)
        if phrase and f" {phrase} " in f" {text} ":
            matches[targets] = max(matches.get(targets, 0), len(phrase.split()))
    for targets in list(matches):  # a subset match is redundant when its superset matched too
        if any(set(targets) < set(other) for other in matches):
            del matches[targets]
    if matches:
        top = [targets for targets, score in matches.items() if score == max(matches.values())]
        if len(top) > 1:
            return "Please narrow the source question: " + ", ".join(sorted({n for ts in top for n in ts})) + "."
        targets = top[0]
        if any(name.casefold() not in by_name for name in targets):
            return "Reviewed source is not available for this topic in this build."
        combined = "\n\n".join(by_name[name.casefold()].text for name in targets)
        return combined if len(combined) <= MAX_RESULT else "Ask separately for: " + ", ".join(targets) + "."

    # 3. deterministic search across every reviewed name, alias, summary and excerpt body.
    # Header and line metadata are excluded. Rare meaningful terms count most; generic or very
    # common single terms are not evidence. Ambiguous equal scores narrow, never dump arbitrary code.
    if not meaningful:
        return no_match()
    prepared = []
    for evidence in index:
        searchable_lines = []
        for line in evidence.text.splitlines()[1:]:  # drop the version/module header only
            if not re.fullmatch(r"lines \d+-\d+:", line.strip()):
                searchable_lines.append(line)
        search_text = _normalize(evidence.name + " " + " ".join(evidence.aliases) +
                                 " " + "\n".join(searchable_lines))
        name_text = _normalize(evidence.name + " " + " ".join(evidence.aliases))
        prepared.append((evidence, set(search_text.split()), set(name_text.split())))
    frequency = {tok: sum(tok in doc_tokens for _e, doc_tokens, _n in prepared) for tok in meaningful}
    if len(meaningful) == 1 and frequency[meaningful[0]] > max(2, len(prepared) // 3):
        return no_match()
    required = 1 if len(meaningful) == 1 else max(2, (len(meaningful) + 1) // 2)
    scored = []
    for evidence, doc_tokens, name_tokens in prepared:
        matched = [tok for tok in meaningful if tok in doc_tokens]
        if len(matched) < required:
            continue
        score = sum(1.0 / frequency[tok] for tok in matched)
        name_hits = sum(tok in name_tokens for tok in matched)
        scored.append(((round(score, 12), len(matched), name_hits), evidence))
    if not scored:
        return no_match()
    best_key = max(key for key, _e in scored)
    best = sorted(evidence.name for key, evidence in scored if key == best_key)
    if len(best) > 1:
        return "Please narrow the source question: " + ", ".join(best[:5]) + "."
    return by_name[best[0].casefold()].text


def inspect_source_tool() -> Tool:
    index = build_index()

    async def inspect_source(ctx: ToolContext, args: dict) -> str:
        if not isinstance(args, dict) or set(args) != {"query"}:
            return "Give one short source topic."
        return lookup(index, args["query"])

    return Tool(
        "inspect_source",
        "Read reviewed source for implementation questions only. Topics: bill rounding/weights/charges, "
        "free model pricing/sorting, model_choice (photo routing, choice, think_model), formatting, "
        "quoted receipt photos, image processing, catalogue refresh. Supply a topic or function, never paths. "
        "No runtime data, configuration, credentials, logs or chat history.",
        {"type": "object",
         "properties": {"query": {"type": "string", "maxLength": 160}},
         "required": ["query"], "additionalProperties": False},
        inspect_source,
    )
