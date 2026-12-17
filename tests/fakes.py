import json
from io import BytesIO
from types import SimpleNamespace

from PIL import Image

from sigbot.config import Config
from sigbot.models import Message


def make_cfg(store=None, **overrides):
    """A live Settings object (what consumers hold in production) on an in-memory database.
    Overrides for deploy-time Config fields go to the constructor; everything else is written
    through the settings layer, so tests exercise the same path as production writes."""
    from sigbot.settings import DEFINITIONS, Settings
    from sigbot.store import Store
    values = dict(
        signal_api_url="http://signal",
        bot_number="+15555550100",
        bot_uuid="uuid-bot",
        llm_base_url="http://llm",
        llm_api_key="key",
        timezone="Asia/Seoul",  # pinned: tests assert exact times; any fixed zone works, this one matches them
        group_id="G==",
        model="test/model",
        members={"uuid-alice": "Alice", "uuid-bob": "Bob"},
        db_path=":memory:",
        persona_path="no-such-persona-file.md",  # tests never seed the repo's real persona
    )
    carriers = ("model", "group_id", "group_ids", "dm_allowlist")  # seed-time merge, like load_config
    seeded = {k: overrides.pop(k) for k in list(overrides) if k in carriers}
    runtime = {k: overrides.pop(k) for k in list(overrides) if k in DEFINITIONS}
    values.update(overrides)
    values.update({k: v for k, v in seeded.items() if k in ("model", "group_id")})
    cfg = Config(**values)
    # carrier fields seed group_ids/model/dm_allowlist exactly like load_config does in production
    if "group_ids" in seeded:
        cfg.group_ids = list(seeded["group_ids"])
        cfg.group_ids = list(dict.fromkeys(g for g in (cfg.group_id, *cfg.group_ids) if g))  # the post-init merge
    if cfg.group_id or cfg.group_ids:
        cfg.legacy["group_ids"] = list(cfg.group_ids)
    if cfg.model:
        cfg.legacy["model"] = cfg.model
    if "dm_allowlist" in seeded:
        cfg.legacy["dm_allowlist"] = list(seeded["dm_allowlist"])
    elif cfg.dm_allowlist:
        cfg.legacy["dm_allowlist"] = list(cfg.dm_allowlist)
    settings = Settings(store or Store(":memory:"), cfg)
    for key, value in runtime.items():
        settings.set(key, value)
    return settings


def make_msg(**overrides) -> Message:
    values = dict(
        timestamp=1_000_000,
        sender_uuid="uuid-alice",
        sender_number="+15555550111",
        sender_name="Alice",
        text="hello",
        group_id="G==",
    )
    values.update(overrides)
    return Message(**values)


class FakeSignal:
    def __init__(self):
        self.sent = []    # (recipient, text, quote, mentions)
        self.attachments = []  # (index in sent, [(content_type, filename, data)]) for sends with attachments
        self.typing_calls = []
        self.actions = []  # ("react"|"poll"|"close_poll"|"pin"|"unpin", recipient, ...)
        self.group_list = [{"internal_id": "G==", "name": "Pals", "members": ["uuid-alice", "uuid-bob", "uuid-bot"]}]
        self.profile_names = {}  # raw member id -> (given, last), like SignalClient.group_member_names

    async def send(self, recipient, text, *, quote=None, mentions=(), styled=True, attachments=()):
        self.sent.append((recipient, text, quote, list(mentions)))
        if attachments := list(attachments):
            self.attachments.append((len(self.sent) - 1, attachments))
        return 5_000_000 + len(self.sent)  # SignalClient.send returns the parsed timestamp

    async def typing(self, recipient, on=True):
        self.typing_calls.append(on)

    async def react(self, recipient, emoji, target_author, timestamp):
        self.actions.append(("react", recipient, emoji, target_author, timestamp))

    async def remove_reaction(self, recipient, emoji, target_author, timestamp):
        self.actions.append(("unreact", recipient, emoji, target_author, timestamp))

    async def create_poll(self, recipient, question, answers, allow_multiple=False):
        self.actions.append(("poll", recipient, question, list(answers), allow_multiple))
        return 7_000_000 + len(self.actions)

    async def close_poll(self, recipient, poll_timestamp):
        self.actions.append(("close_poll", recipient, poll_timestamp))

    async def pin(self, group, target_author, timestamp, *, unpin=False):
        self.actions.append(("unpin" if unpin else "pin", group, target_author, timestamp))

    async def groups(self):
        return self.group_list

    async def group_member_names(self, internal_id):
        group = next((g for g in self.group_list if g["internal_id"] == internal_id), None)
        return {m: self.profile_names[m] for m in (group or {}).get("members", []) if m in self.profile_names}

    async def attachment(self, attachment_id):
        return image_for_id(attachment_id)


class Silence:
    """Scripted as a FakeLLM reply to mimic a dead call: one chunk arrives, then nothing ever again
    (the silence watchdog in sigbot/brain.py is what should end it)."""


SILENCE = Silence()


def _usage_chunk(prompt: int, completion: int):
    """The stream-final chunk providers send with include_usage: no choices, just the counts."""
    return SimpleNamespace(choices=[], usage=SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion))


class Usage:
    """A scripted reply wrapped with exact token counts: the stream emits the usage chunk at the end,
    the way providers do when include_usage is on. Usage(reply, prompt, completion)."""

    def __init__(self, reply, prompt: int, completion: int):
        self.reply, self.prompt, self.completion = reply, prompt, completion


def _chunk(content=None, fragments=(), keepalive=False):
    if keepalive:
        return SimpleNamespace(choices=[], usage=None)
    delta = SimpleNamespace(
        content=content,
        tool_calls=[
            SimpleNamespace(index=i, id=fid, type="function", function=SimpleNamespace(name=name, arguments=args))
            for i, fid, name, args in fragments
        ] or None,
    )
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)], usage=None)


class FakeStream:
    """The async-iterator shape of a streamed completion: content in small fragments, tool calls
    fragmented across chunks the way providers send them (id+name first, arguments in pieces)."""

    def __init__(self, reply):
        self._reply = reply

    def __aiter__(self):
        return self._iterate()

    async def close(self):
        pass

    async def _iterate(self):
        import asyncio as _asyncio

        usage = self._reply if isinstance(self._reply, Usage) else None
        if usage:
            self._reply = usage.reply
        if isinstance(self._reply, Silence):
            yield _chunk(content="")
            await _asyncio.sleep(120)  # the watchdog fires long before this ends
            return
        if isinstance(self._reply, str):
            text = self._reply
            for i in range(0, max(len(text), 1), 7):
                yield _chunk(content=text[i:i + 7])
        else:
            for n, (name, args) in enumerate(self._reply):
                yield _chunk(fragments=[(n, f"call{n}", name, "")])
                payload = json.dumps(args)
                mid = max(len(payload) // 2, 1)
                yield _chunk(fragments=[(n, None, None, payload[:mid])])
                yield _chunk(fragments=[(n, None, None, payload[mid:])])
        if usage:
            yield _usage_chunk(usage.prompt, usage.completion)


class FakeLLM:
    """Stands in for AsyncOpenAI. Each scripted reply is a string (final answer), a list of
    (tool_name, args_dict) tool calls, an Exception to raise, or SILENCE (a stream that dies)."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs):
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if kwargs.get("stream"):
            return FakeStream(reply)
        if isinstance(reply, str):
            message = SimpleNamespace(content=reply, tool_calls=None)
        else:
            message = SimpleNamespace(
                content=None,
                tool_calls=[
                    SimpleNamespace(id=f"call{i}", function=SimpleNamespace(name=name, arguments=json.dumps(args)))
                    for i, (name, args) in enumerate(reply)
                ],
            )
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def make_image(fmt="JPEG", size=(2, 2), color=(120, 60, 30)) -> bytes:
    image = Image.new("RGB", size, color)
    out = BytesIO()
    image.save(out, fmt)
    return out.getvalue()


def image_for_id(attachment_id: str) -> bytes:
    seed = sum(attachment_id.encode())
    color = (40 + seed % 180, 30 + seed % 120, 20 + seed % 90)
    suffix = attachment_id.rsplit(".", 1)[-1].lower() if "." in attachment_id else ""
    fmt = {"png": "PNG", "webp": "WEBP"}.get(suffix, "JPEG")
    return make_image(fmt, color=color)


def make_pdf(pages: list[str], pad: bool = True) -> bytes:
    """A tiny real PDF with text per page ("" = a page without text, like a scan); text is padded past the scanned-PDF heuristic."""
    n = len(pages)
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{' '.join(f'{4 + 2 * i} 0 R' for i in range(n))}] /Count {n} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i, text in enumerate(pages):
        if pad and text and len(text) < 220:
            text = text + " " + ("text layer " * 20)
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> "
            f"/Contents {5 + 2 * i} 0 R >>".encode()
        )
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode("latin-1") if text else b""
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    out = b"%PDF-1.4\n"
    offsets = []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % off for off in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return out
