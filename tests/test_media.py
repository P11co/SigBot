import pytest

from sigbot.media import STICKER_MIME_TYPE, kind
from sigbot.models import Attachment


@pytest.mark.parametrize(("content_type", "filename", "expected"), [
    ("image/jpeg", None, "image"),
    ("IMAGE/PNG; charset=binary", None, "image"),
    ("", "picture.heic", "image"),
    ("audio/mpeg", "song.mp3", "audio"),
    ("application/octet-stream", "voice.opus", "audio"),
    ("video/mp4", None, "video"),
    ("", "clip.mov", "video"),
    ("application/pdf", None, "document"),
    ("", "notes.md", "document"),
    (STICKER_MIME_TYPE, None, "sticker"),
    ("application/x-unknown", "mystery.bin", "other"),
    ("video/mp4", "song.mp3", "video"),  # a recognized MIME type wins over the file name
    ("audio/mpeg", "clip.mp4", "audio"),
])
def test_kind_comes_from_normalized_mime_then_filename_suffix(content_type, filename, expected):
    assert kind(Attachment("a", content_type, filename)) == expected


def test_heic_is_normalized_to_jpeg():
    from io import BytesIO

    from PIL import Image
    from pillow_heif import register_heif_opener

    from sigbot.media import normalize_image

    register_heif_opener()
    out = BytesIO()
    Image.new("RGB", (3, 2), (200, 30, 20)).save(out, "HEIF")

    normalized = normalize_image(out.getvalue(), "image/heic")

    assert normalized is not None
    data, content_type = normalized
    assert content_type == "image/jpeg"
    with Image.open(BytesIO(data)) as image:
        assert image.format == "JPEG" and image.size == (3, 2)


def test_large_png_is_recompressed_within_the_image_limit():
    import random
    from io import BytesIO

    from PIL import Image

    from sigbot.media import MAX_IMAGE_BYTES, normalize_image

    side = 1200
    noise = random.Random(0).randbytes(side * side * 3)
    out = BytesIO()
    Image.frombytes("RGB", (side, side), noise).save(out, "PNG", optimize=True)
    assert len(out.getvalue()) > MAX_IMAGE_BYTES

    normalized = normalize_image(out.getvalue(), "image/png")

    assert normalized is not None
    data, content_type = normalized
    assert content_type == "image/jpeg" and len(data) <= MAX_IMAGE_BYTES


def test_animated_gif_becomes_a_static_first_frame_png():
    from io import BytesIO

    from PIL import Image

    from sigbot.media import normalize_image

    first = Image.new("RGB", (2, 2), (255, 0, 0))
    second = Image.new("RGB", (2, 2), (0, 0, 255))
    out = BytesIO()
    first.save(out, "GIF", save_all=True, append_images=[second], duration=100, loop=0)

    normalized = normalize_image(out.getvalue(), "image/gif")

    assert normalized is not None
    data, content_type = normalized
    assert content_type == "image/png"
    with Image.open(BytesIO(data)) as image:
        assert image.format == "PNG" and not getattr(image, "is_animated", False)
        assert image.convert("RGB").getpixel((0, 0)) == (255, 0, 0)


def test_decompression_bomb_returns_none(monkeypatch):
    from PIL import Image

    from sigbot.media import normalize_image

    def bomb(*args, **kwargs):
        raise Image.DecompressionBombError("too many pixels")

    monkeypatch.setattr(Image, "open", bomb)
    assert normalize_image(b"png", "image/png") is None


def test_wide_image_is_resized_to_the_long_side_limit():
    from io import BytesIO

    from PIL import Image

    from sigbot.media import MAX_IMAGE_SIDE, normalize_image

    out = BytesIO()
    Image.new("RGB", (2500, 1000), (10, 20, 30)).save(out, "JPEG", quality=95)
    normalized = normalize_image(out.getvalue(), "image/jpeg")

    assert normalized is not None
    with Image.open(BytesIO(normalized[0])) as image:
        assert max(image.size) == MAX_IMAGE_SIDE and image.size[0] == MAX_IMAGE_SIDE


def test_exif_orientation_is_applied():
    from io import BytesIO

    from PIL import Image

    from sigbot.media import normalize_image

    exif = Image.Exif()
    exif[274] = 6  # rotate 90° for display
    out = BytesIO()
    Image.new("RGB", (2, 1), (1, 2, 3)).save(out, "JPEG", exif=exif)
    normalized = normalize_image(out.getvalue(), "image/jpeg")

    assert normalized is not None
    with Image.open(BytesIO(normalized[0])) as image:
        assert image.size == (1, 2)


def test_oversized_image_is_refused_before_decoding(monkeypatch, tmp_path):
    """Pillow only warns between 1x and 2x MAX_IMAGE_PIXELS — the explicit check must refuse first.
    Uses a lowered threshold so the test doesn't allocate hundreds of megabytes."""
    import io
    from PIL import Image
    from sigbot.media import normalize_image

    buf = io.BytesIO()
    Image.new("RGB", (20, 20), (255, 0, 0)).save(buf, "PNG")
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)  # 20x20 = 400 > 100
    assert normalize_image(buf.getvalue(), "image/png") is None
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 10_000)
    assert normalize_image(buf.getvalue(), "image/png") is not None
