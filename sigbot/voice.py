"""Voice replies: "@<bot> voice …" gets its answer as speech too. Speech comes from the
OpenAI-compatible /audio/speech endpoint of LLM_BASE_URL, using the models in voice_models (empty =
voice replies off); the endpoint must offer speech synthesis for those models.

The trigger — a message to the bot starting with one of the voice_words setting's words — is parsed
here, never by the LLM. The answer text is sent as usual with the audio attached,
so it stays searchable; Signal shows the audio with a play button (the REST API can't mark voice notes).
"""
from __future__ import annotations

import io
import logging
import re
import wave
from dataclasses import dataclass
from datetime import date

import openai

log = logging.getLogger(__name__)

MAX_SPOKEN_CHARS = 600  # ≈ 60 s of speech in English; denser scripts run a little longer

VOICE_GUIDANCE = (
    "Your answer will be read aloud and sent as a voice message (with the text alongside). Write it to be "
    "heard: a few short sentences, conversational, no formatting markers, lists, links or emoji."
)

_MARKERS = re.compile(r"\*\*|\|\||[*~`]")
_URL = re.compile(r"https?://\S+")
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D]")
_SENTENCE_END = re.compile(r"[.!?。…\n]")


@dataclass
class Audio:
    data: bytes
    content_type: str
    filename: str


def voice_request(text: str, bot_name: str, voice_words) -> str | None:
    """The request without its voice word when it starts with one of voice_words (after the
    @mention), else None. "@sigbot voice what's up" -> "@sigbot what's up"."""
    triggers = {w.casefold() for w in voice_words}
    words = text.split()
    mention = bool(words) and words[0].lower() == f"@{bot_name}".lower()
    rest = words[1:] if mention else words
    if not rest or rest[0].casefold().rstrip(":,") not in triggers:
        return None
    return " ".join(words[:1] * mention + rest[1:])


def spoken_text(text: str, limit: int = MAX_SPOKEN_CHARS) -> str:
    """The answer as it should be spoken: no formatting markers, links or emoji, cut at a sentence end."""
    text = _EMOJI.sub("", _MARKERS.sub("", _URL.sub("", text)))
    text = re.sub(r"[ \t]+", " ", text).strip()
    if len(text) <= limit:
        return text
    ends = [m.end() for m in _SENTENCE_END.finditer(text, 0, limit)]
    cut = ends[-1] if ends and ends[-1] > limit // 2 else (text.rfind(" ", 0, limit) if " " in text[:limit] else limit)
    return text[:cut].strip()


def pcm_to_wav(pcm: bytes, rate: int = 44100, channels: int = 1) -> bytes:
    """16-bit little-endian PCM (what /audio/speech returns by default) in a WAV container."""
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()


def _pcm_params(content_type: str) -> tuple[int, int]:
    """rate and channels from e.g. "audio/pcm;rate=44100;channels=1"."""
    params = dict(p.strip().split("=", 1) for p in content_type.split(";")[1:] if "=" in p)
    return int(params.get("rate", 44100)), int(params.get("channels", 1))


class Voice:
    def __init__(self, llm, cfg):
        self.llm = llm  # AsyncOpenAI or compatible
        self.cfg = cfg  # settings: voice_models and voice_daily_cap are read live, per use
        self._day: date | None = None
        self._count = 0

    def take(self, today: date) -> bool:
        """Count one voice reply against today's cap; False when it's used up."""
        if self._day != today:
            self._day, self._count = today, 0
        if self._count >= self.cfg.voice_daily_cap:
            return False
        self._count += 1
        return True

    async def speak(self, text: str, first: str | None = None) -> Audio:
        """Speech for the text from the first model that works, trying the model `first` (a chat's /model pick)
        before the others; raises the last error if none does."""
        if not text:
            raise ValueError("nothing to say")
        error: Exception = RuntimeError("no voice models configured")
        for m in sorted(self.cfg.voice_models, key=lambda m: m["model"] != first):
            fmt = m.get("format", "mp3")
            try:
                resp = await self.llm.audio.speech.create(
                    model=m["model"], input=text, voice=m.get("voice") or openai.omit, response_format=fmt,
                )
            except Exception as e:
                log.warning("voice model %s failed (%s)", m["model"], type(e).__name__)
                error = e
                continue
            content_type = resp.response.headers.get("content-type", "")
            if content_type.startswith("audio/pcm") or fmt == "pcm":
                return Audio(pcm_to_wav(resp.content, *_pcm_params(content_type)), "audio/wav", "sigbot.wav")
            return Audio(resp.content, "audio/mpeg", "sigbot.mp3")
        raise error
