"""What each attachment is and how to show it to a model.

STICKER_MIME_TYPE is internal: signal-cli 0.14.8 sticker events carry only packId/stickerId, so
sticker attachments are represented with this sentinel type; it is never a real Signal MIME type.
"""
from __future__ import annotations

import asyncio
from io import BytesIO
from pathlib import PurePath
from typing import Literal

from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

from sigbot.files import file_type
from sigbot.models import Attachment

register_heif_opener()
Image.MAX_IMAGE_PIXELS = 40_000_000  # decompression-bomb guard, enforced explicitly in normalize_image

MAX_IMAGES = 3
MAX_IMAGE_BYTES = 4 * 1024 * 1024  # providers reject larger images (Anthropic: 5 MB)
MAX_IMAGE_SIDE = 2048
JPEG_QUALITY = 85
NORMALIZE_TIMEOUT = 10  # seconds
IMAGE_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}

STICKER_MIME_TYPE = "application/x-signal-sticker"

IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif", ".bmp", ".tif", ".tiff"})
AUDIO_SUFFIXES = frozenset({".aac", ".m4a", ".mp3", ".wav", ".flac", ".ogg", ".oga", ".opus", ".amr", ".wma"})
VIDEO_SUFFIXES = frozenset({".mp4", ".m4v", ".mov", ".webm", ".mkv", ".avi", ".3gp", ".mpg", ".mpeg"})

_FORMAT_MIME = {"JPEG": "image/jpeg", "PNG": "image/png", "GIF": "image/gif", "WEBP": "image/webp"}


def _mime_type(content_type: str) -> str:
    return content_type.split(";")[0].strip().lower()


def kind(a: Attachment) -> Literal["image", "audio", "video", "document", "sticker", "other"]:
    """The attachment's media kind: MIME type first, with the file name as the fallback."""
    mime = _mime_type(a.content_type)
    if mime == STICKER_MIME_TYPE:
        return "sticker"
    if mime.startswith("image/"):
        return "image"
    if mime.startswith("audio/"):
        return "audio"
    if mime.startswith("video/"):
        return "video"
    if file_type(a.content_type, a.filename) is not None:
        return "document"

    suffix = PurePath(a.filename).suffix.lower() if a.filename else ""
    if suffix in IMAGE_SUFFIXES:
        return "image"
    if suffix in AUDIO_SUFFIXES:
        return "audio"
    if suffix in VIDEO_SUFFIXES:
        return "video"
    return "other"


def _jpeg_bytes(image: Image.Image) -> bytes:
    if image.mode in {"RGBA", "LA"} or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        image = Image.alpha_composite(background, rgba).convert("RGB")
    elif image.mode not in {"RGB", "L"}:
        image = image.convert("RGB")
    out = BytesIO()
    image.save(out, "JPEG", quality=JPEG_QUALITY, optimize=True)
    return out.getvalue()


def _png_bytes(image: Image.Image) -> bytes:
    out = BytesIO()
    image.save(out, "PNG", optimize=True)
    return out.getvalue()


def normalize_image(data: bytes, content_type: str) -> tuple[bytes, str] | None:
    """Model-safe image bytes and their MIME type, or None when the image can't be decoded safely.

    Small JPEG/PNG/GIF/WebP images pass through unchanged unless orientation or animation requires
    re-encoding. HEIC/HEIF, TIFF, BMP and oversized images become JPEG; animated GIF/WebP become a
    first-frame PNG. Blocking: use normalize_image_async from async code.
    """
    try:
        with Image.open(BytesIO(data)) as opened:
            # Pillow only *warns* between 1x and 2x MAX_IMAGE_PIXELS, so the exception guard alone
            # lets a 79 MP image decode fully; check the size before copying anything.
            if opened.size[0] * opened.size[1] > Image.MAX_IMAGE_PIXELS:
                return None
            original_format = (opened.format or "").upper()
            animated = bool(getattr(opened, "is_animated", False))
            rotated = opened.getexif().get(274) not in (None, 1)
            opened.seek(0)
            image = ImageOps.exif_transpose(opened).copy()

        mime = _mime_type(content_type)
        too_big = len(data) > MAX_IMAGE_BYTES or max(image.size) > MAX_IMAGE_SIDE
        passthrough = (
            not too_big and not animated and not rotated
            and mime in IMAGE_TYPES and _FORMAT_MIME.get(original_format) == mime
        )
        if passthrough:
            return data, mime

        if too_big:
            image = ImageOps.contain(image, (MAX_IMAGE_SIDE, MAX_IMAGE_SIDE), Image.Resampling.LANCZOS)
            out = _jpeg_bytes(image)
            return (out, "image/jpeg") if len(out) <= MAX_IMAGE_BYTES else None

        if animated and original_format in {"GIF", "WEBP"}:
            out = _png_bytes(image)
            if len(out) <= MAX_IMAGE_BYTES:
                return out, "image/png"

        out = _jpeg_bytes(image)
        return (out, "image/jpeg") if len(out) <= MAX_IMAGE_BYTES else None
    except Exception:
        return None


async def normalize_image_async(
    data: bytes, content_type: str, timeout: float = NORMALIZE_TIMEOUT
) -> tuple[bytes, str] | None:
    """normalize_image in a worker thread, given up after `timeout` seconds."""
    try:
        return await asyncio.wait_for(asyncio.to_thread(normalize_image, data, content_type), timeout)
    except TimeoutError:
        return None
