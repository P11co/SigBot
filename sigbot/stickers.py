"""Sticker hints from the packs signal-cli downloads into its config directory.

signal-cli's message JSON exposes only pack/sticker ids for a sticker — never the image. But the
daemon downloads every received sticker pack into <config>/stickers/<packId>/: a manifest.json
with the pack title and per-sticker emoji hints (the same hints Signal clients use for search and
accessibility), plus the sticker images themselves. Reading the manifest is local and free.

Pack contents are immutable once published, so manifests are cached forever; missing packs are
not cached, since a pack can appear after the first sticker from it arrives.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

_HEX = re.compile(r"[0-9a-f]+")


class Stickers:
    def __init__(self, packs_dir: str | Path):
        self.dir = Path(packs_dir)
        self._cache: dict[str, dict] = {}

    def hint(self, pack_id: str, sticker_id: int | str) -> tuple[str, str] | None:
        """(emoji, pack title) for the sticker, or None when nothing is known."""
        manifest = self._manifest(pack_id)
        if manifest is None:
            return None
        entries = {s.get("id"): s for s in manifest.get("stickers") or [] if isinstance(s, dict)}
        if isinstance(cover := manifest.get("cover"), dict):
            entries.setdefault(cover.get("id"), cover)
        try:
            entry = entries.get(int(sticker_id))
        except (TypeError, ValueError):
            entry = None
        emoji = (entry or {}).get("emoji") or ""
        title = manifest.get("title") or ""
        if not emoji and not title:
            return None
        return emoji, title

    def image(self, pack_id: str, sticker_id: int | str) -> bytes | None:
        """The sticker's image bytes (usually WebP), or None when unknown."""
        manifest = self._manifest(pack_id)
        if manifest is None:
            return None
        entries = {s.get("id"): s for s in manifest.get("stickers") or [] if isinstance(s, dict)}
        if isinstance(cover := manifest.get("cover"), dict):
            entries.setdefault(cover.get("id"), cover)
        try:
            entry = entries.get(int(sticker_id))
        except (TypeError, ValueError):
            return None
        name = str((entry or {}).get("file") or sticker_id)
        if not name or "/" in name or "\\" in name or name.startswith("."):
            return None
        try:
            return (self.dir / pack_id.lower() / name).read_bytes()
        except OSError:
            return None

    def _manifest(self, pack_id: str) -> dict | None:
        pack_id = pack_id.lower()
        if pack_id in self._cache:
            return self._cache[pack_id]
        if not _HEX.fullmatch(pack_id):  # wire input — never let it become a path
            return None
        try:
            manifest = json.loads((self.dir / pack_id / "manifest.json").read_text())
        except (OSError, ValueError):
            return None  # not cached: the pack may still be downloaded later
        if isinstance(manifest, dict):
            self._cache[pack_id] = manifest
            return manifest
        return None
