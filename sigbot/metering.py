"""Usage metering for the non-streamed call sites. Streamed replies meter themselves inside
run_tools (sigbot/brain.py); captions, transcription and OCR go through plain create() and record
here. One rule everywhere: metering degrades, it never breaks the work it measures."""
from __future__ import annotations

import logging
import time

log = logging.getLogger(__name__)


def record_response(store, kind: str, model: str, resp, chat: str = "") -> None:
    """Meter one non-streamed completion, content-free. Exact counts when the provider returned
    usage, a flagged chars/4 estimate when it didn't; never raises."""
    try:
        usage = getattr(resp, "usage", None)
        prompt = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion = int(getattr(usage, "completion_tokens", 0) or 0)
        estimated = not (prompt or completion)
        if estimated:
            try:
                text = resp.choices[0].message.content or ""
            except Exception:
                text = ""
            completion = len(text) // 4
        store.record_usage(kind, model, chat, prompt, completion, estimated, int(time.time()))
    except Exception:
        log.warning("usage recording failed", exc_info=True)
