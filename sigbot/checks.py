from __future__ import annotations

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
    """Whether the catalogue says ordinary text use costs nothing; None when it doesn't say."""
    pricing = raw.get("pricing")
    if isinstance(pricing, dict) and "prompt" in pricing and "completion" in pricing:
        try:
            return float(pricing["prompt"]) == 0 and float(pricing["completion"]) == 0
        except (TypeError, ValueError):
            pass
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

