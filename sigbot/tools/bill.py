"""split_bill: exact bill splitting. The model works out who had what (and asks when that's unclear);
the arithmetic, the receipt checks and the rounding happen here, in exact fractions."""
from __future__ import annotations

from fractions import Fraction

from sigbot.tools import Tool, ToolContext

SPLITS = ("proportional", "equal")


def _money(value, what: str) -> Fraction:
    """An amount as an exact fraction; accepts "12.50", 12.5 or "₩12,000"."""
    text = str(value).strip().replace(",", "").lstrip("$€£₩¥ ")
    try:
        return Fraction(text)
    except (ValueError, ZeroDivisionError):
        raise ValueError(f"{what}: {value!r} is not an amount") from None


def _fmt(amount: Fraction, decimals: int) -> str:
    units = round(amount * 10**decimals)
    whole, frac = divmod(abs(units), 10**decimals)
    return f"{'-' * (units < 0)}{whole:,}" + (f".{frac:0{decimals}d}" if decimals else "")


def _share(name: str, part: Fraction) -> str:
    return name if part == 1 else f"{name} ({part.numerator}/{part.denominator})"


def _check_names(names, people: list[str], what: str) -> list[str]:
    names = [str(n).strip() for n in names]
    if not names:
        raise ValueError(f"{what} has nobody it belongs to — ask the group who had it")
    if unknown := [n for n in names if n not in people]:
        raise ValueError(f"{what}: {', '.join(unknown)} not in people ({', '.join(people)})")
    return names


def _ways(args) -> int | None:
    raw = args.get("ways")
    if raw is None or isinstance(raw, bool):
        return None if raw is None else -1
    try:
        ways = int(raw)
    except (TypeError, ValueError):
        return -1
    if isinstance(raw, float) and raw != ways:
        return -1
    return ways


def split_equal(args: dict) -> tuple[str, dict]:
    """The agreed equal split of one final total, with no line items or charges."""
    if args.get("items"):
        raise ValueError("equal_split splits a total equally without items — pass either items or equal_split with total")
    if args.get("charges"):
        raise ValueError("equal_split takes the final total directly — include tax/tip in total, or use items + charges")
    decimals = int(args.get("decimals", 2))
    if not 0 <= decimals <= 3:
        raise ValueError("decimals must be 0–3")
    if args.get("total") is None:
        raise ValueError("equal_split needs a positive total")
    total = _money(args["total"], "total")
    if total <= 0:
        raise ValueError("equal_split needs a positive total")
    unit = Fraction(1, 10**decimals)
    people = [str(p).strip() for p in args.get("people") or [] if str(p).strip()]
    raw_ways = args.get("ways")
    ways = _ways(args)
    if people and raw_ways is not None and ways != len(people):
        raise ValueError("ways does not match the number of people listed")
    if people:
        if len(people) < 2 or len(set(people)) != len(people):
            raise ValueError("people must list two or more different names")
        exact = {p: total / len(people) for p in people}
        target = round(total / unit) * unit
        paid = {p: (exact[p] // unit) * unit for p in people}
        leftover = round((target - sum(paid.values())) / unit)
        by_remainder = sorted(people, key=lambda p: -(exact[p] - paid[p]))
        extra = by_remainder[:leftover]
        for p in extra:
            paid[p] += unit
        lines = [f"{p}: {_fmt(paid[p], decimals)} — equal share (1/{len(people)})" for p in people]
        lines.append(f"total: {_fmt(sum(paid.values()), decimals)}")
        if extra:
            lines.append(f"rounding: +{_fmt(unit, decimals)} to {', '.join(extra)} so it adds up exactly")
        figures = {"amounts": [(p, _fmt(paid[p], decimals)) for p in people],
                   "total": _fmt(sum(paid.values()), decimals)}
        return "\n".join(lines), figures
    if raw_ways is not None:
        if ways < 2:
            raise ValueError("ways must be an integer of 2 or more")
        base = (total / ways // unit) * unit
        target = round(total / unit) * unit
        leftover = round((target - base * ways) / unit)
        high, low = _fmt(base + unit, decimals), _fmt(base, decimals)
        if leftover:
            lines = [f"equal split ({ways} ways): {leftover} × {high}, {ways - leftover} × {low}",
                     f"total: {_fmt(target, decimals)}",
                     f"rounding: +{_fmt(unit, decimals)} to {leftover} of {ways} shares so it adds up exactly"]
            counts = [(leftover, high), (ways - leftover, low)]
        else:
            lines = [f"equal split ({ways} ways): {ways} × {low}", f"total: {_fmt(target, decimals)}"]
            counts = [(ways, low)]
        figures = {"counts": counts, "amounts": [], "total": _fmt(target, decimals)}
        return "\n".join(lines), figures
    raise ValueError("equal_split needs either people (2+ names) or ways (2+)")


def split(args: dict) -> tuple[str, dict]:
    if bool(args.get("equal_split")):
        return split_equal(args)
    people = [str(p).strip() for p in args.get("people") or []]
    if len(people) < 2 or len(set(people)) != len(people):
        raise ValueError("people must list two or more different names")
    decimals = int(args.get("decimals", 2))
    if not 0 <= decimals <= 3:
        raise ValueError("decimals must be 0–3")
    unit = Fraction(1, 10**decimals)

    owed_items = {p: Fraction(0) for p in people}
    had: dict[str, list[str]] = {p: [] for p in people}
    items_total = Fraction(0)
    for i, item in enumerate(args.get("items") or [], 1):
        what = f"item {i} ({item.get('name') or '?'})"
        price = _money(item.get("price"), what)
        weights = item.get("weights") or {}
        names = list(weights) if weights else item.get("shared_by") or []
        names = people if names == ["all"] or names == "all" else _check_names(names, people, what)
        parts = {n: Fraction(str(weights.get(n, 1))) for n in names}
        if any(w <= 0 for w in parts.values()):
            raise ValueError(f"{what}: weights must be positive")
        for n, w in parts.items():
            owed_items[n] += price * w / sum(parts.values())
            had[n].append(_share(item.get("name") or "?", w / sum(parts.values())))
        items_total += price
    if not items_total:
        raise ValueError("no items — read the receipt's line items first")

    checks = []
    if args.get("subtotal") is not None:
        subtotal = _money(args["subtotal"], "subtotal")
        if subtotal != items_total:
            raise ValueError(f"the items add up to {_fmt(items_total, decimals)} but the subtotal is "
                             f"{_fmt(subtotal, decimals)} — re-read the receipt (a price may be on the wrong line, "
                             "or a quantity's price may be per unit) or ask the group")
        checks.append("items = subtotal ✓")

    owed_charges = {p: Fraction(0) for p in people}
    charges_total = Fraction(0)
    for c in args.get("charges") or []:
        what = c.get("name") or "charge"
        amount = _money(c.get("amount"), what)
        rule = c.get("split")
        if rule == "proportional":
            for p in people:
                owed_charges[p] += amount * owed_items[p] / items_total
        elif rule == "equal":
            for p in people:
                owed_charges[p] += amount / len(people)
        elif isinstance(rule, list):  # only these people share it, equally
            names = _check_names(rule, people, what)
            for n in names:
                owed_charges[n] += amount / len(names)
        else:
            raise ValueError(f"{what}: say how to split it — \"proportional\", \"equal\" or a list of names "
                             "(ask the group if they didn't say)")
        charges_total += amount

    grand = items_total + charges_total
    if args.get("total") is not None:
        total = _money(args["total"], "total")
        if total != grand:
            raise ValueError(f"items + charges = {_fmt(grand, decimals)} but the receipt total is "
                             f"{_fmt(total, decimals)} — a charge may be missing, counted twice, or already "
                             "included (e.g. tip); re-read the receipt or ask the group")
        checks.append("adds up to the total ✓")

    # Round down to the unit, then hand out the leftover units by largest remainder (ties: list order).
    exact = {p: owed_items[p] + owed_charges[p] for p in people}
    target = round(grand / unit) * unit
    paid = {p: (exact[p] // unit) * unit for p in people}
    leftover = round((target - sum(paid.values())) / unit)
    by_remainder = sorted(people, key=lambda p: -(exact[p] - paid[p]))
    extra = by_remainder[:leftover]
    for p in extra:
        paid[p] += unit

    charge_rules = ", ".join(f"{c.get('name') or 'charge'} {_fmt(_money(c['amount'], ''), decimals)} "
                             f"{c['split'] if isinstance(c['split'], str) else 'split by ' + ', '.join(c['split'])}"
                             for c in args.get("charges") or [])
    lines = [f"{p}: {_fmt(paid[p], decimals)} — {', '.join(had[p]) or 'no items'}" for p in people]
    if charge_rules:
        lines.append(f"charges: {charge_rules}")
    lines.append(f"total: {_fmt(sum(paid.values()), decimals)}" + (f" ({', '.join(checks)})" if checks else ""))
    if extra:
        lines.append(f"rounding: +{_fmt(unit, decimals)} to {', '.join(extra)} so it adds up exactly")
    figures = {"amounts": [(p, _fmt(paid[p], decimals)) for p in people], "total": _fmt(sum(paid.values()), decimals)}
    return "\n".join(lines), figures


def render_bill(figures: dict) -> str:
    """The 🧾 line: the split's amounts and total, rendered by code from the exact results (R-c).
    No 🧾 line means the numbers were not computed by code. Amounts only — who had what is the
    model's prose to explain, the money is code's to vouch for."""
    if figures.get("counts"):
        parts = " · ".join(f"{n} × {amount}" for n, amount in figures["counts"])
        return f"🧾 {parts} · total {figures['total']}"
    amounts = figures["amounts"]
    if len(amounts) > 5:  # one per line past five: the inline form stops being readable
        lines = [f"{name} {amount}" for name, amount in amounts]
        return "🧾 " + "\n".join(lines) + f"\ntotal {figures['total']}"
    inline = " · ".join(f"{name} {amount}" for name, amount in amounts)
    return f"🧾 {inline} · total {figures['total']}"


def bill_tools() -> list[Tool]:
    async def split_bill(ctx: ToolContext, args: dict) -> str:
        text, figures = split(args)
        ctx.bill[:] = [figures]  # the last successful call in a reply is the one the 🧾 line renders
        return text

    return [
        Tool(
            "split_bill",
            "Exact bill split: give every line item with who had it, plus tax/tip/fees/discounts with how each is "
            "split; returns what each person pays, rounded so it adds up exactly. For an agreed equal split, "
            "pass equal_split with the final total and either people or ways. It refuses (with what's missing) "
            "when an item has no owner, a charge has no split rule, or the receipt doesn't add up. Never do "
            "bill arithmetic yourself.",
            {
                "type": "object",
                "properties": {
                    "people": {"type": "array", "items": {"type": "string"}, "description": "everyone paying"},
                    "items": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "price": {"type": "string", "description": "line total as printed, e.g. \"98.00\""},
                                "shared_by": {"type": "array", "items": {"type": "string"},
                                              "description": 'who had it (split equally); ["all"] = everyone'},
                                "weights": {"type": "object", "additionalProperties": {"type": "number"},
                                            "description": 'unequal shares instead of shared_by, e.g. {"Sara": 2, '
                                                           '"Chris": 1}'},
                            },
                            "required": ["name", "price"],
                        },
                    },
                    "charges": {
                        "type": "array",
                        "description": "tax, tip, service fee, discount (negative amount)",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "amount": {"type": "string"},
                                "split": {"description": '"proportional" (to what each person had), "equal", '
                                                         "or a list of names who share it equally"},
                            },
                            "required": ["name", "amount", "split"],
                        },
                    },
                    "subtotal": {"type": "string", "description": "printed subtotal, to check the items"},
                    "total": {"type": "string", "description": "printed total, to check everything"},
                    "decimals": {"type": "integer", "description": "currency decimals: 2 for $/€, 0 for ₩/¥"},
                    "equal_split": {"type": "boolean", "description": "true to divide total equally without line items (only when everyone agreed to an equal split)"},
                    "ways": {"type": "integer", "description": "number of equal shares (2+) when using equal_split without listing names in people"},
                },
                "required": [],
            },
            split_bill,
        )
    ]
