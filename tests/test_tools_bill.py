import pytest

from sigbot.tools import ToolRegistry
from sigbot.tools.bill import bill_tools, split

PEOPLE = ["Sara", "Diana", "Chris"]
SIDES = [{"name": "caesar", "price": "14.50", "shared_by": ["all"]},
         {"name": "spinach", "price": "11.00", "shared_by": ["all"]},
         {"name": "potato", "price": "9.50", "shared_by": ["all"]}]
STEAKS = [{"name": "filet", "price": "49", "shared_by": ["Sara"]},
          {"name": "filet", "price": "49", "shared_by": ["Diana"]},
          {"name": "rib eye", "price": "52", "shared_by": ["Chris"]}]
TAX_TIP = [{"name": "tax", "amount": "17.02", "split": "proportional"},
           {"name": "tip", "amount": "75.00", "split": "proportional"}]


def amounts(out):
    return {line.split(":")[0]: line.split(":")[1].split("—")[0].strip() for line in out.splitlines()
            if line.split(":")[0] in PEOPLE + ["A", "B", "C"]}


def test_steakhouse_receipt_splits_exactly():
    out, _figures = split({"people": PEOPLE, "items": STEAKS + SIDES, "charges": TAX_TIP, "subtotal": "185.00", "total": "$277.02"})
    assert amounts(out) == {"Sara": "90.84", "Diana": "90.84", "Chris": "95.34"}
    assert "Sara: 90.84 — filet, caesar (1/3), spinach (1/3), potato (1/3)" in out
    assert "total: 277.02 (items = subtotal ✓, adds up to the total ✓)" in out
    assert "rounding: +0.01 to Chris so it adds up exactly" in out


def test_equal_tax_and_tip_and_a_two_way_item():
    items = [{"name": "filet", "price": "98", "shared_by": ["Sara", "Diana"]},
             {"name": "rib eye", "price": "52", "shared_by": ["Chris"]}, *SIDES]
    charges = [{"name": "tax", "amount": "17.02", "split": "proportional"},
               {"name": "tip", "amount": "75", "split": "equal"}]
    out, _figures = split({"people": PEOPLE, "items": items, "charges": charges})
    assert sum(float(v) for v in amounts(out).values()) == pytest.approx(277.02)
    assert "filet (1/2)" in out


def test_weights_and_charges_for_some_people():
    out, _figures = split({"people": ["A", "B", "C"],
                 "items": [{"name": "beer", "price": "30", "weights": {"A": 2, "B": 1}},
                           {"name": "pizza", "price": "30", "shared_by": ["all"]}],
                 "charges": [{"name": "corkage", "amount": "9", "split": ["A", "C"]}]})
    assert amounts(out) == {"A": "34.50", "B": "20.00", "C": "14.50"}
    assert "beer (2/3)" in out and "corkage 9.00 split by A, C" in out


def test_rounding_remainder_goes_to_the_largest_remainders_then_list_order():
    out, _figures = split({"people": ["A", "B", "C"], "items": [{"name": "x", "price": "10", "shared_by": ["all"]}]})
    assert amounts(out) == {"A": "3.34", "B": "3.33", "C": "3.33"}
    assert "+0.01 to A" in out


def test_won_has_no_decimals():
    out, _figures = split({"people": ["A", "B", "C"], "decimals": 0,
                 "items": [{"name": "삼겹살", "price": "₩100,000", "shared_by": ["all"]}]})
    assert amounts(out) == {"A": "33,334", "B": "33,333", "C": "33,333"} and "total: 100,000" in out


def test_discount_is_a_negative_charge():
    out, _figures = split({"people": ["A", "B"], "items": [{"name": "x", "price": "30", "shared_by": ["A"]},
                                                  {"name": "y", "price": "10", "shared_by": ["B"]}],
                 "charges": [{"name": "coupon", "amount": "-8", "split": "proportional"}]})
    assert amounts(out) == {"A": "24.00", "B": "8.00"}


def test_no_rounding_note_when_it_divides_evenly():
    out, _figures = split({"people": ["A", "B"], "items": [{"name": "x", "price": "10", "shared_by": ["all"]}]})
    assert "rounding" not in out and "charges" not in out


@pytest.mark.parametrize("args, message", [
    ({"people": PEOPLE, "items": [{"name": "rib eye", "price": "52"}]}, "nobody it belongs to — ask the group"),
    ({"people": PEOPLE, "items": [{"name": "x", "price": "5", "shared_by": ["Bob"]}]}, "Bob not in people"),
    ({"people": PEOPLE, "items": STEAKS + SIDES, "subtotal": "17.02"}, "items add up to 185.00 but the subtotal is 17.02"),
    ({"people": PEOPLE, "items": STEAKS + SIDES, "charges": TAX_TIP + [{"name": "tip", "amount": "75", "split": "equal"}],
      "total": "277.02"}, "but the receipt total is 277.02"),
    ({"people": PEOPLE, "items": STEAKS, "charges": [{"name": "tip", "amount": "5"}]}, "tip: say how to split it"),
    ({"people": ["Sara"], "items": STEAKS}, "two or more"),
    ({"people": PEOPLE, "items": []}, "no items"),
    ({"people": PEOPLE, "items": [{"name": "x", "price": "about 5", "shared_by": ["all"]}]}, "is not an amount"),
])
def test_refuses_and_says_what_is_missing(args, message):
    with pytest.raises(ValueError, match=message.replace("(", r"\(").replace(")", r"\)")):
        split(args)


async def test_registered_tool_returns_errors_as_text():
    from datetime import datetime, timezone

    from sigbot.tools import ToolContext

    ctx = ToolContext(chat="G==", asker="uuid-alice", asker_name="Alice", now=datetime.now(timezone.utc))
    registry = ToolRegistry(bill_tools())
    out = await registry.run("split_bill", '{"people": ["A", "B"], "items": [{"name": "x", "price": "9"}]}', ctx)
    assert out.startswith("error:") and "ask the group" in out


# --- the 🧾 line renders code's figures, not the model's ---

def test_the_receipt_line_matches_the_exact_figures():
    from sigbot.tools.bill import render_bill
    _text, figures = split({"people": PEOPLE, "items": STEAKS + SIDES,
                            "charges": TAX_TIP, "subtotal": "185.00", "total": "$277.02"})
    line = render_bill(figures)
    assert line.startswith("🧾 ") and f"total {figures['total']}" in line
    for name, amount in figures["amounts"]:
        assert f"{name} {amount}" in line  # every figure comes from the data, nothing retyped


def test_more_than_five_people_one_per_line():
    from sigbot.tools.bill import render_bill
    line = render_bill({"amounts": [(f"p{i}", "10,000") for i in range(6)], "total": "60,000"})
    assert len(line.splitlines()) == 7  # six people and the total, one per line


async def test_the_tool_keeps_only_the_last_successful_call():
    import json
    from datetime import datetime
    from sigbot.tools import ToolContext
    registry = ToolRegistry(bill_tools())
    ctx = ToolContext("G==", "uuid-alice", "Alice", datetime(2026, 10, 28), is_group=True)
    args = {"people": PEOPLE, "items": STEAKS + SIDES, "charges": TAX_TIP, "subtotal": "185.00", "total": "$277.02"}
    await registry.run("split_bill", json.dumps(args), ctx)
    assert len(ctx.bill[0]["amounts"]) == 3
    two = {"people": ["Sara", "Diana"], "items": STEAKS[:2] + SIDES, "charges": TAX_TIP}
    await registry.run("split_bill", json.dumps(two), ctx)
    assert len(ctx.bill) == 1 and len(ctx.bill[0]["amounts"]) == 2  # the retry replaced, not stacked
    assert not ctx.receipts  # 🧾 is not in ctx.receipts: it confirms figures, nothing was stored


async def test_a_failed_call_leaves_no_figures():
    import json
    from datetime import datetime
    from sigbot.tools import ToolContext
    registry = ToolRegistry(bill_tools())
    ctx = ToolContext("G==", "uuid-alice", "Alice", datetime(2026, 10, 28), is_group=True)
    await registry.run("split_bill", json.dumps({"people": PEOPLE, "items": []}), ctx)
    assert not ctx.bill  # errors raise inside split before figures exist
