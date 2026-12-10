"""Hearing: voice notes and audio files become cached transcripts.

Audio is decoded locally with PyAV and always normalized to 16 kHz mono WAV before it goes to a
transcription model: Signal voice notes are AAC, which some audio-capable providers reject.
"""
from __future__ import annotations

import asyncio
import base64
import io
import logging
import re
import unicodedata
import wave
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo
from difflib import SequenceMatcher

import av

from sigbot.config import Config
from sigbot.models import Attachment
from sigbot.store import Store

log = logging.getLogger(__name__)

MAX_AUDIO_SECONDS = 300
MAX_AUDIO_BYTES = 20 * 1024 * 1024
TRANSCRIBE_TOKENS = 1500
TRANSCRIBE_EXTRA = {"reasoning": {"enabled": False}}
TRANSCRIBE_PROMPT = (
    "Transcribe this voice message exactly, in the language it's spoken in. Reply with only the transcript. "
    "If there is no speech, reply [no speech]."
)
MAX_TRANSCRIPTS = 3  # voice notes/audio transcribed from context or a history scan per invocation
_WORD = re.compile(r"\w+", re.UNICODE)


class AudioError(ValueError):
    """Audio input we can't or shouldn't transcribe."""


@dataclass(frozen=True)
class ConvertedAudio:
    wav: bytes
    seconds: float
    truncated: bool


def _audio_seconds(container, stream) -> float:
    if stream.duration is not None:
        return float(stream.duration * stream.time_base)
    if container.duration is not None:
        return container.duration / 1_000_000
    return 0.0


def convert_audio(data: bytes) -> ConvertedAudio:
    """Any audio PyAV can decode as 16 kHz mono 16-bit WAV, cut to the first five minutes."""
    if len(data) > MAX_AUDIO_BYTES:
        raise AudioError("audio is over 20 MB")
    source = av.open(io.BytesIO(data))
    try:
        stream = next((s for s in source.streams if s.type == "audio"), None)
        if stream is None:
            raise AudioError("no audio stream")
        seconds = _audio_seconds(source, stream)
        limit = MAX_AUDIO_SECONDS * 16000
        samples = 0
        chunks = []
        resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
        def keep(converted) -> bool:
            """Keep a resampled frame up to the cap; False once the cap is full."""
            nonlocal samples
            # bytes(plane) is the whole allocation, alignment padding included — the padding lands in the
            # audio as zero-runs and inflates the duration; only samples * 2 bytes per frame are real.
            pcm = bytes(converted.planes[0])[: converted.samples * 2]
            left = max(0, (limit - samples) * 2)
            chunks.append(pcm[:left])
            samples += len(pcm[:left]) // 2
            return samples < limit

        try:
            full = False
            for frame in source.decode(stream):
                for converted in resampler.resample(frame):
                    if not keep(converted):
                        full = True
                        break
                if full:
                    break
            if not full:
                for converted in resampler.resample(None):
                    keep(converted)
        except Exception as e:
            raise AudioError(f"couldn't decode audio ({type(e).__name__})") from e
        out = io.BytesIO()
        with wave.open(out, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(b"".join(chunks))
        return ConvertedAudio(out.getvalue(), seconds or samples / 16000, full or seconds > MAX_AUDIO_SECONDS)
    finally:
        source.close()


def to_wav(data: bytes) -> bytes:
    """The input audio as 16 kHz mono WAV bytes (the first five minutes at most)."""
    return convert_audio(data).wav


def duration_text(seconds: float) -> str:
    seconds = int(round(seconds))
    if seconds >= 3600:
        return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"
    return f"{seconds // 60}:{seconds % 60:02d}"


def edit_distance(a: str, b: str) -> int:
    """Levenshtein distance, small and dependency-free for wake words."""
    row = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, cb in enumerate(b, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (ca != cb))
    return row[-1]


def words(text: str) -> list[str]:
    return _WORD.findall(text.casefold())


def wake_match(transcript: str, names: list[str]) -> bool:
    """Whether one of the first two spoken words is a wake name, allowing small mishearings.

    Typical mishearings such as "Sigbut" and "Shigabot" are within distance 2 of "sigbot"; "Sigma",
    "signal" and "bigshot" are farther and must not wake it.
    """
    spoken = words(transcript)
    if not spoken:
        return False
    start = spoken[:2]
    for name in names:
        parts = words(name)
        if not parts:
            continue
        if len(parts) == 1:
            if any(edit_distance(w, parts[0]) <= 2 for w in start):
                return True
        elif len(spoken) >= len(parts):
            said = " ".join(spoken[:len(parts)])
            want = " ".join(parts)
            if edit_distance(said, want) <= 2:
                return True
    return False


def script_of(ch: str) -> str | None:
    """The writing system a letter belongs to, from its Unicode name: "LATIN", "CYRILLIC", "DEVANAGARI",
    "CJK", "ARABIC", … None for anything that isn't a letter."""
    if not ch.isalpha():
        return None
    parts = unicodedata.name(ch, "").split()
    if parts[:1] in (["HALFWIDTH"], ["FULLWIDTH"]):
        parts = parts[1:]
    return parts[0] if parts else None


def dominant_script(*texts: str) -> str | None:
    """The script most letters in the texts are written in, when that script isn't Latin; None for
    Latin-script text or text without letters. A voice note's transcript is expected to contain it."""
    counts: dict[str, int] = {}
    for text in texts:
        for ch in text or "":
            if script := script_of(ch):
                counts[script] = counts.get(script, 0) + 1
    if not counts:
        return None
    top = max(counts, key=counts.get)
    return None if top == "LATIN" else top


def suspicious(transcript: str, script: str | None) -> bool:
    """Whether a transcript looks like a model failure rather than speech worth keeping: empty, or —
    when the chat around it is written in a non-Latin script — three or more words with no letter of
    that script (a model that romanized or translated the speech instead of transcribing it)."""
    text = transcript.strip()
    if not text:
        return True
    if script is None or len(words(text)) < 3:
        return False
    return not any(script_of(ch) == script for ch in text)


class Transcriber:
    """Audio attachment -> cached transcript, trying cfg.transcribe_models in order."""

    def __init__(
        self, cfg: Config, store: Store, llm, fetch_attachment: Callable[[str], Awaitable[bytes]] | None
    ):
        self.cfg = cfg
        self.store = store
        self.llm = llm
        self.fetch_attachment = fetch_attachment
        self._day: date | None = None
        self._count = 0

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.transcribe_models and self.fetch_attachment is not None)

    def take(self, today: date) -> bool:
        if self._day != today:
            self._day, self._count = today, 0
        if self._count >= self.cfg.transcribe_daily_cap:
            log.warning("daily transcription cap of %d reached", self.cfg.transcribe_daily_cap)
            return False
        self._count += 1
        return True

    async def __call__(self, attachment: Attachment, *, script: str | None = None) -> dict | None:
        """The cached/new transcript row for one audio attachment, or None when hearing is off or fails.
        `script` is the non-Latin script the surrounding chat is written in (dominant_script), if any."""
        if known := self.store.transcripts([attachment.id]):
            return known[attachment.id]
        if not self.enabled:
            return None
        if not self.take(datetime.now(ZoneInfo(self.cfg.timezone)).date()):
            return None
        try:
            data = await self.fetch_attachment(attachment.id)
            converted = await asyncio.to_thread(convert_audio, data)
        except Exception as e:
            log.warning("audio %s couldn't be prepared (%s)", attachment.id, type(e).__name__)
            return None
        encoded = base64.b64encode(converted.wav).decode()
        best = ""
        best_model = self.cfg.transcribe_models[0]
        for model in self.cfg.transcribe_models:
            try:
                resp = await self.llm.chat.completions.create(
                    model=model,
                    max_tokens=TRANSCRIBE_TOKENS,
                    extra_body=TRANSCRIBE_EXTRA,
                    messages=[{"role": "user", "content": [
                        {"type": "text", "text": TRANSCRIBE_PROMPT},
                        {"type": "input_audio", "input_audio": {"data": encoded, "format": "wav"}},
                    ]}],
                )
                text = (resp.choices[0].message.content or "").strip()
                from sigbot.metering import record_response
                record_response(self.store, "transcribe", model, resp)
            except Exception as e:
                log.warning("transcription model %s failed (%s)", model, type(e).__name__)
                continue
            if not suspicious(text, script):
                best, best_model = text, model
                break
            if text and not best:
                best, best_model = text, model
        else:
            if not best:
                return None
            best = f"{best} (might be misheard)"
        if converted.truncated:
            best = f"{best}\n(only the first 5 minutes)"
        self.store.set_transcript(attachment.id, best, converted.seconds, best_model)
        return self.store.transcripts([attachment.id])[attachment.id]
