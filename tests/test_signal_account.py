import io
import json

import httpx
import pytest
from PIL import Image

from sigbot.onboarding import Account
from sigbot.signal_account import Bridge, BridgeError, qr_modules, qr_rows


def bridge(handler):
    return Bridge(httpx.AsyncClient(base_url="http://signal", transport=httpx.MockTransport(handler)))


async def test_accounts_reads_both_shapes_the_bridge_has_used():
    b = bridge(lambda request: httpx.Response(200, json=["+15555550100"]))
    assert await b.accounts() == [Account("+15555550100", "")]
    b = bridge(lambda request: httpx.Response(200, json=[{"number": "+15555550100", "aci": "uuid-bot"}]))
    assert await b.accounts() == [Account("+15555550100", "uuid-bot")]


async def test_register_then_verify_send_what_the_bridge_expects():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, request.content))
        return httpx.Response(201)

    b = bridge(handler)
    await b.register("+15555550100", "signalcaptcha://abc")
    await b.register("+15555550100", "signalcaptcha://abc", voice=True)
    await b.verify("+15555550100", "123456")
    await b.set_profile_name("+15555550100", "sigbot")
    assert seen[0][:2] == ("POST", "/v1/register/+15555550100")
    assert json.loads(seen[0][2]) == {"captcha": "signalcaptcha://abc"}
    assert json.loads(seen[1][2]) == {"captcha": "signalcaptcha://abc", "use_voice": True}
    assert seen[2][:2] == ("POST", "/v1/register/+15555550100/verify/123456")
    assert seen[3][:2] == ("PUT", "/v1/profiles/+15555550100") and json.loads(seen[3][2]) == {"name": "sigbot"}


async def test_failures_carry_the_bridges_own_reason():
    b = bridge(lambda request: httpx.Response(400, json={"error": "Captcha required for verification"}))
    with pytest.raises(BridgeError, match="Captcha required"):
        await b.register("+15555550100", "x")

    def refuse(request):
        raise httpx.ConnectError("connection refused")

    with pytest.raises(BridgeError, match="connection refused"):
        await bridge(refuse).accounts()
    with pytest.raises(BridgeError, match="HTTP 502"):
        await bridge(lambda request: httpx.Response(502)).accounts()


async def test_people_and_groups_keep_only_what_setup_can_use():
    def handler(request):
        if request.url.path.startswith("/v1/contacts/"):
            assert request.url.params["all_recipients"] == "true"
            return httpx.Response(200, json=[
                {"uuid": "uuid-alice", "number": "+15555550101", "name": "", "profile": {"given_name": "Alice", "lastname": "A"}},
                {"uuid": "uuid-bot", "number": "+15555550100", "name": "", "profile": {}},
                {"uuid": "", "number": "+15555550102", "name": "No Id"},
            ])
        return httpx.Response(200, json=[
            {"name": "Friends", "id": "group.abc", "internal_id": "G==", "members": ["a", "b", "c"]},
            {"name": "Broken", "id": "group.x"},
        ])

    b = bridge(handler)
    assert await b.people("+15555550100") == [
        {"uuid": "uuid-alice", "number": "+15555550101", "name": "Alice A"},
        {"uuid": "uuid-bot", "number": "+15555550100", "name": ""},
    ]
    assert await b.groups("+15555550100") == [{"internal_id": "G==", "name": "Friends", "members": 3}]


async def test_account_uuid_falls_back_to_the_accounts_own_contact_entry():
    def old_bridge(request):
        if request.url.path == "/v1/accounts":
            return httpx.Response(200, json=["+15555550100"])
        return httpx.Response(200, json=[{"uuid": "uuid-bot", "number": "+15555550100"}])

    assert await bridge(old_bridge).account_uuid("+15555550100") == "uuid-bot"
    new = bridge(lambda request: httpx.Response(200, json=[{"number": "+15555550100", "aci": "uuid-new"}]))
    assert await new.account_uuid("+15555550100") == "uuid-new"

    def nothing(request):
        if request.url.path == "/v1/accounts":
            return httpx.Response(200, json=["+15555550100"])
        return httpx.Response(400, json={"error": "no"})

    assert await bridge(nothing).account_uuid("+15555550100") == ""


def picture(modules, scale=6, border=24):
    """A clean rendering of a module grid, like the bridge's: dark squares on white with a margin."""
    size = len(modules)
    image = Image.new("L", (size * scale + 2 * border, size * scale + 2 * border), 255)
    for y, row in enumerate(modules):
        for x, dark in enumerate(row):
            if dark:
                image.paste(0, (border + x * scale, border + y * scale, border + (x + 1) * scale, border + (y + 1) * scale))
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def sample_code(size=25):
    """A grid with the three finder patterns of a QR code and a fixed scatter elsewhere."""
    grid = [[(x * 7 + y * 3) % 5 == 0 for x in range(size)] for y in range(size)]
    for oy, ox in ((0, 0), (0, size - 7), (size - 7, 0)):
        for y in range(7):
            for x in range(7):
                ring = max(abs(x - 3), abs(y - 3))
                grid[oy + y][ox + x] = ring != 2
    for i in range(size):  # the bottom and right edges must be dark somewhere for the outline to be found
        grid[size - 1][i] = grid[size - 1][i] or i % 2 == 0
        grid[i][size - 1] = grid[i][size - 1] or i % 2 == 0
    return grid


@pytest.mark.parametrize("scale", [3, 6, 11])
def test_qr_picture_reads_back_as_its_modules(scale):
    grid = sample_code()
    assert qr_modules(picture(grid, scale=scale)) == grid


def test_qr_rows_pair_modules_into_lines_with_a_light_border():
    grid = sample_code()
    rows = qr_rows(grid, quiet=2)
    assert len(rows) == (25 + 4 + 1) // 2 and all(len(row) == 29 for row in rows)
    assert rows[0] == [(False, False)] * 29          # the border
    assert rows[1][2] == (True, True)                 # modules (0,0) and (0,1): finder corner
    assert rows[1][1] == (False, False)


def test_unreadable_pictures_are_refused():
    with pytest.raises(BridgeError):
        qr_modules(b"not a picture")
    blank = io.BytesIO()
    Image.new("L", (50, 50), 255).save(blank, "PNG")
    with pytest.raises(BridgeError, match="blank"):
        qr_modules(blank.getvalue())
    with pytest.raises(BridgeError, match="could not be read"):
        qr_modules(picture([[True] * 10 for _ in range(10)]))
