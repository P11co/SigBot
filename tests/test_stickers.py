import json

from sigbot.media import STICKER_MIME_TYPE
from sigbot.models import Attachment
from sigbot.stickers import Stickers
from sigbot.store import Store

PACK = "3044281a51307306e5442f2e9070953a"


def make_pack(tmp_path, pack=PACK, title="Croco's Feelings", stickers=((0, "😎"), (14, "📰"))):
    d = tmp_path / pack
    d.mkdir(parents=True)
    entries = [{"id": i, "emoji": e, "file": str(i)} for i, e in stickers]
    (d / "manifest.json").write_text(json.dumps(
        {"title": title, "author": "An Artist", "cover": entries[0], "stickers": entries}))
    for i, _ in stickers:
        (d / str(i)).write_bytes(f"webp-bytes-{i}".encode())
    return d


def test_hint_returns_emoji_and_pack_title(tmp_path):
    make_pack(tmp_path)
    stickers = Stickers(tmp_path)
    assert stickers.hint(PACK, 14) == ("📰", "Croco's Feelings")
    assert stickers.hint(PACK, "0") == ("😎", "Croco's Feelings")  # ids arrive as strings in attachment ids


def test_hint_unknown_pack_and_sticker(tmp_path):
    make_pack(tmp_path)
    stickers = Stickers(tmp_path)
    assert stickers.hint("aaaa" * 8, 0) is None


def test_hint_unknown_sticker_id_still_gives_title(tmp_path):
    make_pack(tmp_path)
    assert Stickers(tmp_path).hint(PACK, 999) == ("", "Croco's Feelings")


def test_hint_cover_only_and_missing_emoji(tmp_path):
    d = tmp_path / PACK
    d.mkdir(parents=True)
    (d / "manifest.json").write_text(json.dumps({
        "title": "Cover Pack", "cover": {"id": 3, "emoji": "🎨", "file": "3"}, "stickers": []}))
    stickers = Stickers(tmp_path)
    assert stickers.hint(PACK, 3) == ("🎨", "Cover Pack")


def test_corrupt_or_missing_manifest_is_no_hint(tmp_path):
    d = tmp_path / PACK
    d.mkdir(parents=True)
    (d / "manifest.json").write_text("not json")
    assert Stickers(tmp_path).hint(PACK, 0) is None
    (d / "manifest.json").write_text(json.dumps({"title": "", "stickers": []}))
    assert Stickers(tmp_path).hint(PACK, 0) is None


def test_pack_id_is_never_a_path(tmp_path):
    make_pack(tmp_path)
    stickers = Stickers(tmp_path)
    assert stickers.hint("../" + PACK, 0) is None
    assert stickers.hint("zz" + PACK[2:], 0) is None  # not hex


def test_manifests_are_cached_but_misses_are_not(tmp_path):
    make_pack(tmp_path)
    stickers = Stickers(tmp_path)
    assert stickers.hint("aa" * 16, 0) is None
    make_pack(tmp_path, pack="aa" * 16, title="Late Pack")  # pack downloaded after the first sticker
    assert stickers.hint("aa" * 16, 0) == ("😎", "Late Pack")

    assert stickers.hint(PACK, 0)[1] == "Croco's Feelings"  # first lookup caches the manifest
    (tmp_path / PACK / "manifest.json").write_text(json.dumps({"title": "Changed", "stickers": []}))
    assert stickers.hint(PACK, 0)[1] == "Croco's Feelings"  # pack contents are immutable; cached


def test_store_attachment_note_uses_the_hint(tmp_path):
    make_pack(tmp_path)
    store = Store(":memory:", sticker_dir=tmp_path)
    row = {"attachments": [Attachment(f"sticker:{PACK}:14", STICKER_MIME_TYPE),
                           Attachment("sticker:deadbeef:2", STICKER_MIME_TYPE)]}
    assert store.attachment_notes(row) == ' [sticker 📰 "Croco\'s Feelings"] [sticker]'


def test_store_without_sticker_dir_is_plain(tmp_path):
    store = Store(":memory:")
    row = {"attachments": [Attachment(f"sticker:{PACK}:14", STICKER_MIME_TYPE)]}
    assert store.attachment_notes(row) == " [sticker]"


def test_image_reads_the_sticker_file(tmp_path):
    make_pack(tmp_path)
    stickers = Stickers(tmp_path)
    assert stickers.image(PACK, 14) == b"webp-bytes-14"
    assert stickers.image(PACK, 999) is None
    assert stickers.image("aa" * 16, 0) is None  # unknown pack
    assert stickers.image("../" + PACK, 0) is None


def test_image_falls_back_to_the_id_as_file_name(tmp_path):
    d = tmp_path / PACK
    d.mkdir(parents=True)
    (d / "manifest.json").write_text(json.dumps(
        {"title": "T", "stickers": [{"id": 2, "emoji": "😎"}]}))  # no "file" field
    (d / "2").write_bytes(b"data")
    assert Stickers(tmp_path).image(PACK, 2) == b"data"
