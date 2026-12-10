"""The Signal bridge calls that create and inspect the bot's own account, for `sigbot setup`:
registering a number, linking to an existing account, and listing the people and groups the
account has seen. The running bot does not use this; its traffic goes through signal_client.py.
"""
from __future__ import annotations

import io

import httpx
from PIL import Image

from sigbot.onboarding import Account

CAPTCHA_URL = "https://signalcaptchas.org/registration/generate.html"
CAPTCHA_PREFIX = "signalcaptcha://"


class BridgeError(RuntimeError):
    """A bridge call that failed, with a message fit to show as it is."""


def _reason(response: httpx.Response) -> str:
    """The bridge's own error text when it sent one, else the HTTP status."""
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict) and body.get("error"):
        return str(body["error"])
    return response.text.strip()[:200] or f"HTTP {response.status_code}"


def _name(entry: dict) -> str:
    """The best display name a contact entry carries."""
    profile = entry.get("profile") or {}
    parts = [profile.get("given_name") or "", profile.get("lastname") or ""]
    return entry.get("name") or " ".join(p for p in parts if p) or entry.get("profile_name") or entry.get("username") or ""


class Bridge:
    """Account setup over signal-cli-rest-api. Every failure is a BridgeError."""

    def __init__(self, http: httpx.AsyncClient):
        self.http = http

    async def _call(self, method: str, path: str, **kwargs) -> httpx.Response:
        try:
            response = await self.http.request(method, path, **kwargs)
        except httpx.HTTPError as e:
            raise BridgeError(str(e) or type(e).__name__) from e
        if response.status_code >= 400:
            raise BridgeError(_reason(response))
        return response

    async def accounts(self) -> list[Account]:
        """The accounts the bridge holds. Its older versions list bare numbers, newer ones add each
        account's id."""
        out = []
        for entry in (await self._call("GET", "/v1/accounts")).json() or []:
            if isinstance(entry, str):
                out.append(Account(entry))
            elif isinstance(entry, dict) and entry.get("number"):
                out.append(Account(entry["number"], entry.get("aci") or entry.get("uuid") or ""))
        return out

    async def register(self, number: str, captcha: str, voice: bool = False) -> None:
        """Ask Signal to send the verification code to `number`, by SMS or by a call."""
        body: dict = {"captcha": captcha}
        if voice:
            body["use_voice"] = True
        await self._call("POST", f"/v1/register/{number}", json=body, timeout=90)

    async def verify(self, number: str, code: str) -> None:
        await self._call("POST", f"/v1/register/{number}/verify/{code}", timeout=90)

    async def set_profile_name(self, number: str, name: str) -> None:
        await self._call("PUT", f"/v1/profiles/{number}", json={"name": name})

    async def link_qr(self, device_name: str) -> bytes:
        """Start linking this bridge to an existing account: the PNG of the QR code to scan."""
        response = await self._call("GET", "/v1/qrcodelink", params={"device_name": device_name}, timeout=90)
        return response.content

    async def people(self, number: str) -> list[dict]:
        """Everyone the account has seen, as {uuid, number, name}; entries without a UUID are dropped."""
        response = await self._call("GET", f"/v1/contacts/{number}", params={"all_recipients": "true"})
        out = []
        for entry in response.json() or []:
            if isinstance(entry, dict) and entry.get("uuid"):
                out.append({"uuid": entry["uuid"], "number": entry.get("number") or "", "name": _name(entry)})
        return out

    async def groups(self, number: str) -> list[dict]:
        """The groups the account is in, as {internal_id, name, members}."""
        out = []
        for entry in (await self._call("GET", f"/v1/groups/{number}")).json() or []:
            if isinstance(entry, dict) and entry.get("internal_id"):
                out.append({"internal_id": entry["internal_id"], "name": entry.get("name") or "",
                            "members": len(entry.get("members") or [])})
        return out

    async def account_uuid(self, number: str) -> str:
        """The account's own id: from the account list when the bridge reports it there, otherwise
        from the account's entry for itself among the people it knows. "" when neither has it."""
        for account in await self.accounts():
            if account.number == number and account.uuid:
                return account.uuid
        try:
            people = await self.people(number)
        except BridgeError:
            return ""
        return next((person["uuid"] for person in people if person["number"] == number), "")


# --- QR code: from the bridge's PNG to characters a terminal can show ---

def qr_modules(png: bytes) -> list[list[bool]]:
    """Read a QR code picture into its grid of modules (True = dark).

    The picture is a clean rendering, not a photo: every module is the same whole number of pixels
    and the code is upright. The top-left finder pattern starts with a dark run seven modules wide,
    which gives the module size; the grid is then read at each module's centre.
    """
    try:
        image = Image.open(io.BytesIO(png)).convert("L")
    except Exception as e:
        raise BridgeError("the bridge did not return a QR code picture") from e
    dark = image.point(lambda value: 255 if value < 128 else 0)
    box = dark.getbbox()
    if box is None:
        raise BridgeError("the QR code picture is blank")
    left, top, right, bottom = box
    pixels = dark.load()
    run = 0
    while left + run < right and pixels[left + run, top]:
        run += 1
    module = run / 7
    size = round((right - left) / module) if module >= 1 else 0
    if size < 21 or (size - 17) % 4 or abs((bottom - top) - (right - left)) > module:
        raise BridgeError("the QR code picture could not be read")
    return [[bool(pixels[min(right - 1, int(left + (x + 0.5) * module)), min(bottom - 1, int(top + (y + 0.5) * module))])
             for x in range(size)] for y in range(size)]


def qr_rows(modules: list[list[bool]], quiet: int = 2) -> list[list[tuple[bool, bool]]]:
    """Pair the module rows two to a text line, with a light border: each cell is (upper dark,
    lower dark), for drawing with half-block characters."""
    width = len(modules[0]) + 2 * quiet
    blank = [False] * width
    padded = [blank] * quiet + [[False] * quiet + row + [False] * quiet for row in modules] + [blank] * quiet
    if len(padded) % 2:
        padded.append(blank)
    return [list(zip(padded[y], padded[y + 1])) for y in range(0, len(padded), 2)]
