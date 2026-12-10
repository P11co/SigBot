import json

import httpx
from fakes import make_msg

from sigbot.signal_client import SignalClient, group_recipient


def client_with(handler):
    http = httpx.AsyncClient(base_url="http://signal", transport=httpx.MockTransport(handler))
    return SignalClient(http, "+15555550100")


def test_group_recipient_matches_rest_api_id():
    # signal-cli-rest-api ids are "group." + base64(internal_id)
    assert group_recipient("INTERNAL==") == "group.SU5URVJOQUw9PQ=="


async def test_send_with_quote_and_mention():
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return httpx.Response(201, json={"timestamp": "1234"})

    quote = make_msg(timestamp=900, sender_number="+15555550111", text="pizza?")
    ts = await client_with(handler).send("group.x", "@Alice yes", quote=quote, mentions=[(0, 6, "uuid-alice")])

    assert ts == 1234
    assert seen["path"] == "/v2/send"
    assert seen["body"] == {
        "message": "@Alice yes",
        "number": "+15555550100",
        "recipients": ["group.x"],
        "quote_timestamp": 900,
        "quote_author": "+15555550111",
        "quote_message": "pizza?",
        "mentions": [{"author": "uuid-alice", "start": 0, "length": 6}],
        "text_mode": "styled",
    }


async def test_send_unstyled_has_no_text_mode():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(201, json={"timestamp": "1"})

    await client_with(handler).send("group.x", "*raw*", styled=False)
    assert seen["body"] == {"message": "*raw*", "number": "+15555550100", "recipients": ["group.x"]}


async def test_typing_uses_put_and_delete_and_never_raises():
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path, json.loads(request.content)))
        return httpx.Response(500)

    client = client_with(handler)
    await client.typing("group.x", True)
    await client.typing("group.x", False)
    assert calls == [
        ("PUT", "/v1/typing-indicator/+15555550100", {"recipient": "group.x"}),
        ("DELETE", "/v1/typing-indicator/+15555550100", {"recipient": "group.x"}),
    ]


async def test_attachment_download():
    def handler(request):
        assert request.url.path == "/v1/attachments/att1.jpg"
        return httpx.Response(200, content=b"IMG")

    assert await client_with(handler).attachment("att1.jpg") == b"IMG"


async def test_receive_reconnects_and_skips_bad_frames(monkeypatch):
    import asyncio

    from websockets.exceptions import ConnectionClosedError

    import sigbot.signal_client as sc

    class FakeWS:
        def __init__(self, frames, then=None):
            self.frames, self.then = frames, then

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def __aiter__(self):
            return self._gen()

        async def _gen(self):
            for f in self.frames:
                yield f
            if self.then:
                raise self.then

    script = [
        OSError("connection refused"),
        FakeWS(['{"n": 1}', "not json"], then=ConnectionClosedError(None, None)),
        FakeWS(['{"n": 2}']),
    ]
    urls, sleeps = [], []

    def fake_connect(url, **kw):
        urls.append(url)
        step = script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step

    async def fake_sleep(d):
        sleeps.append(d)

    monkeypatch.setattr(sc, "connect", fake_connect)
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    client = SignalClient(httpx.AsyncClient(base_url="http://signal:8080"), "+15555550100")
    events = client.receive()
    got = [await anext(events), await anext(events)]
    await events.aclose()

    assert got == [{"n": 1}, {"n": 2}]
    assert urls[0] == "ws://signal:8080/v1/receive/+15555550100"
    assert len(urls) == 3 and sleeps == [1, 1]  # backoff resets after a good connection


async def test_send_parses_json_rpc_list_response():
    # signal-cli-rest-api in json-rpc mode answers /v2/send with a list (v0.101)
    def handler(request):
        return httpx.Response(201, json=[{"timestamp": "1793257564188"}])

    assert await client_with(handler).send("group.x", "hi") == 1793257564188


async def test_send_without_timestamp_returns_none():
    assert await client_with(lambda r: httpx.Response(201, json=[])).send("group.x", "hi") is None
    assert await client_with(lambda r: httpx.Response(201, json={})).send("group.x", "hi") is None


async def test_group_member_names_from_profiles():
    groups = [{"internal_id": "OTHER", "members": ["uuid-x"]},
              {"internal_id": "G==", "members": ["uuid-sara", "+15555550100", "uuid-chris", "uuid-noprofile"]}]
    contacts = [
        {"uuid": "uuid-sara", "profile": {"given_name": "Sara", "lastname": "Lee"}},
        {"uuid": "uuid-chris", "profile": {"given_name": "Chris", "lastname": ""}},
        {"uuid": "uuid-noprofile", "profile": {"given_name": ""}, "name": ""},
        {"uuid": "uuid-x", "profile": {"given_name": "Elsewhere"}},
    ]

    def handler(request):
        if request.url.path == "/v1/groups/+15555550100":
            return httpx.Response(200, json=groups)
        assert request.url.path == "/v1/contacts/+15555550100"
        assert request.url.params["all_recipients"] == "true"
        return httpx.Response(200, json=contacts)

    names = await client_with(handler).group_member_names("G==")
    assert names == {"uuid-sara": ("Sara", "Lee"), "uuid-chris": ("Chris", "")}


async def test_groups_lists_internal_id_name_and_members():
    raw = [{"id": "group.abc", "internal_id": "G==", "name": "Pals", "members": ["uuid-a", "+15555550111"],
            "admins": [], "blocked": False},
           {"internal_id": "H==", "name": None}]

    def handler(request):
        assert request.url.path == "/v1/groups/+15555550100"
        return httpx.Response(200, json=raw)

    assert await client_with(handler).groups() == [
        {"internal_id": "G==", "name": "Pals", "members": ["uuid-a", "+15555550111"]},
        {"internal_id": "H==", "name": "", "members": []},
    ]


def recording_client(calls, status=204, body=None):
    def handler(request):
        calls.append((request.method, request.url.path, json.loads(request.content)))
        return httpx.Response(status, json=body) if body is not None else httpx.Response(status)

    return client_with(handler)


async def test_react_payload():
    calls = []
    await recording_client(calls).react("group.x", "👍", "+15555550111", 1000)
    assert calls == [("POST", "/v1/reactions/+15555550100",
                      {"reaction": "👍", "recipient": "group.x", "target_author": "+15555550111", "timestamp": 1000})]


async def test_create_and_close_poll_payloads():
    calls = []
    ts = await recording_client(calls, 201, {"timestamp": "1793257564188"}).create_poll(
        "group.x", "pizza or sushi?", ["pizza", "sushi"], allow_multiple=True)
    assert ts == 1793257564188
    assert calls[0] == ("POST", "/v1/polls/+15555550100", {"recipient": "group.x", "question": "pizza or sushi?",
                                                       "answers": ["pizza", "sushi"],
                                                       "allow_multiple_selections": True})
    await recording_client(calls).close_poll("group.x", 1793257564188)
    assert calls[1] == ("DELETE", "/v1/polls/+15555550100", {"recipient": "group.x", "poll_timestamp": "1793257564188"})


async def test_create_poll_accepts_a_json_rpc_list():
    calls = []
    client = recording_client(calls, 201, [{"timestamp": "42"}])
    assert await client.create_poll("+15555550111", "q?", ["a", "b"]) == 42
    assert calls[0][2]["allow_multiple_selections"] is False


async def test_pin_and_unpin_payloads():
    calls = []
    client = recording_client(calls, 200, {})
    await client.pin("group.x", "uuid-bob", 900)
    await client.pin("group.x", "uuid-bob", 900, unpin=True)
    body = {"target_author": "uuid-bob", "timestamp": 900}
    assert calls == [("POST", "/v1/groups/+15555550100/group.x/pin-message", body),
                     ("DELETE", "/v1/groups/+15555550100/group.x/pin-message", body)]


async def test_action_errors_raise():
    import pytest

    with pytest.raises(httpx.HTTPStatusError):
        await recording_client([], 400, {"error": "bad"}).react("group.x", "👍", "+15555550111", 1)


async def test_remove_reaction_payload():
    calls = []
    await recording_client(calls).remove_reaction("group.x", "⏳", "+15555550111", 1000)
    assert calls == [("DELETE", "/v1/reactions/+15555550100",
                      {"reaction": "⏳", "recipient": "group.x", "target_author": "+15555550111", "timestamp": 1000})]


async def test_send_with_an_attachment_as_a_data_uri():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(201, json={"timestamp": "1"})

    await client_with(handler).send("group.x", "hi", attachments=[("audio/mpeg", "sigbot.mp3", b"ID3")])
    assert seen["body"]["base64_attachments"] == ["data:audio/mpeg;filename=sigbot.mp3;base64,SUQz"]
