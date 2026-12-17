from __future__ import annotations

import math
from dataclasses import dataclass
from typing import NamedTuple

import httpx


@dataclass(frozen=True)
class CatalogueEntry:
    """One model in an endpoint's catalogue, in the endpoint's own order.

    None means the endpoint does not publish that fact. `free` is true only when the catalogue
    makes free use explicit (zero prompt and completion prices, or the provider's `:free` id);
    it never means "probably cheap".
    """
    id: str
    position: int
    name: str = ""
    tools: bool | None = None
    images: bool | None = None
    context_length: int | None = None
    free: bool | None = None


class ModelInfo(NamedTuple):
    """What the endpoint says about a model. None = unknown (the endpoint doesn't say, or couldn't be asked)."""
    found: bool | None
    tools: bool | None = None
    images: bool | None = None
    audio: bool | None = None
    error: str = ""  # why it couldn't be checked


def _explicitly_free(model: str, raw: dict) -> bool | None:
    """Whether the catalogue says ordinary text use costs nothing; None when it doesn't say. A pricing
    object that mentions either side is the whole answer: incomplete, malformed or non-finite numbers
    mean unknown, never a guess from the id. Only with no prices at all does a `:free` id count."""
    pricing = raw.get("pricing")
    if isinstance(pricing, dict) and any(k in pricing for k in ("prompt", "completion")):
        try:
            prompt, completion = float(pricing["prompt"]), float(pricing["completion"])
        except (KeyError, TypeError, ValueError):
            return None
        if not (math.isfinite(prompt) and math.isfinite(completion)):
            return None
        return prompt == 0 and completion == 0
    return True if model.endswith(":free") else None


class Catalogue:
    """The endpoint's OpenAI-compatible /models list, fetched once and looked up per model. Capabilities
    come from `supported_parameters` and `architecture.input_modalities` where the endpoint publishes
    them; where it doesn't, a model is only checked for its id."""

    def __init__(self, base_url: str, models: dict[str, dict] | None, error: str = ""):
        self.base_url, self.models, self.error = base_url, models, error

    @classmethod
    async def fetch(cls, http: httpx.AsyncClient, base_url: str, api_key: str = "") -> Catalogue:
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        try:
            r = await http.get(f"{base_url.rstrip('/')}/models", headers=headers)
            r.raise_for_status()
            data = r.json()["data"]
            if not isinstance(data, list):
                raise ValueError("the /models answer has no data list")
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as e:
            return cls(base_url, None, str(e) or type(e).__name__)
        return cls(base_url, {m["id"]: m for m in data
                              if isinstance(m, dict) and isinstance(m.get("id"), str) and m.get("id")})

    def info(self, model: str) -> ModelInfo:
        if self.models is None:
            return ModelInfo(found=None, error=self.error)
        if (info := self.models.get(model)) is None:
            return ModelInfo(found=False)
        params = info.get("supported_parameters")
        architecture = info.get("architecture")
        modalities = architecture.get("input_modalities") if isinstance(architecture, dict) else None
        return ModelInfo(
            found=True,
            tools="tools" in params if isinstance(params, list) else None,
            images="image" in modalities if isinstance(modalities, list) else None,
            audio="audio" in modalities if isinstance(modalities, list) else None,
        )

    def entries(self) -> tuple[CatalogueEntry, ...]:
        """Every catalogued model with the facts the picker can display, in endpoint order."""
        if self.models is None:
            return ()
        entries = []
        for position, (model, raw) in enumerate(self.models.items()):
            info = self.info(model)
            context = raw.get("context_length") or raw.get("context_window")
            try:
                context_length = int(context) if context is not None else None
            except (TypeError, ValueError):
                context_length = None
            entries.append(CatalogueEntry(
                model, position,
                name=raw.get("name") if isinstance(raw.get("name"), str) else "",
                tools=info.tools, images=info.images,
                context_length=context_length, free=_explicitly_free(model, raw)))
        return tuple(entries)

    def warnings(self, model: str, images: bool = True) -> list[str]:
        """What's wrong with the model for sigbot: missing, no tool calling, or (if `images`) no image input.
        Endpoints that don't publish capabilities just get skipped."""
        info = self.info(model)
        if info.found is None:
            return [f"couldn't check model capabilities: {info.error}"]
        if not info.found:
            return [f"model {model!r} not found at {self.base_url}"]
        warnings = []
        if info.tools is False:
            warnings.append(f"{model}: no tool calling")
        if images and info.images is False:
            warnings.append(f"{model}: no image input")
        return warnings


def model_sort_key(entry: CatalogueEntry) -> tuple[int, int, int]:
    """Usable reply models first, without pretending the catalogue order is a quality ranking."""
    if entry.tools is True and entry.images is True:
        capability = 0
    elif entry.tools is True and entry.images is None:
        capability = 1
    elif entry.tools is None:
        capability = 2
    elif entry.tools is True:  # explicitly text-only
        capability = 3
    else:
        capability = 4
    cost = 0 if entry.free is True else 1 if entry.free is None else 2
    return capability, cost, entry.position


def model_label(entry: CatalogueEntry) -> str:
    """One compact line: the exact id first, then the facts a first-time operator needs."""
    parts = [
        "tools" if entry.tools is True else "no tools" if entry.tools is False else "tools?",
        "sees images" if entry.images is True else "text only" if entry.images is False else "images?",
    ]
    if entry.free is True:
        parts.append("free text")
    elif entry.free is False:
        parts.append("paid")
    return f"{entry.id} — {' · '.join(parts)}"

