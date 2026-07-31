"""Tests for embedding captions into photos and videos

The photo assertions deliberately read back through Pillow and piexif rather
than inspecting the bytes build_*_bytes returned, so a hand-assembled segment
that no reader accepts fails the test.
"""

import io
import shutil
import struct
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree

import piexif
import pytest
from mutagen.mp4 import MP4
from PIL import Image, IptcImagePlugin

from brightwheel_photos.metadata import (
    IPTC_CAPTION_MAX_BYTES,
    build_exif_bytes,
    build_iptc_bytes,
    write_photo,
    write_video_caption,
)

EMOJI_CAPTION = "Water table💦"
CREATED_AT = datetime(2026, 7, 30, 17, 44, 1, tzinfo=timezone.utc)
DC_NAMESPACE = "http://purl.org/dc/elements/1.1/"
RDF_NAMESPACE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"


def save_photo(comment):
    """Writes a JPEG the way the CLI does and reopens it

    Goes through write_photo rather than assembling the save itself, so these
    tests cover the path the CLI actually takes -- segments spliced into the
    downloaded bytes, not handed to a Pillow re-encode.
    """
    source = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(source, "JPEG")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "photo.jpg"
        write_photo(str(path), source.getvalue(), CREATED_AT, comment)
        return Image.open(io.BytesIO(path.read_bytes()))


def read_iptc_caption(image):
    """Reads IPTC 2:120 back out as text"""
    return IptcImagePlugin.getiptcinfo(image)[(2, 120)].decode("utf-8")


def read_xmp_description(image):
    """Pulls the dc:description value out of the XMP packet

    Parsed as XML rather than sliced out of the string, so a packet that is
    not well formed fails here instead of quietly returning its own markup.
    """
    root = ElementTree.fromstring(image.info["xmp"].decode("utf-8"))
    return root.find(
        f".//{{{DC_NAMESPACE}}}description/"
        f"{{{RDF_NAMESPACE}}}Alt/{{{RDF_NAMESPACE}}}li"
    ).text


def test_iptc_caption_survives_emoji():
    """The bug this all exists for: emoji must round trip intact"""
    assert read_iptc_caption(save_photo(EMOJI_CAPTION)) == EMOJI_CAPTION


def test_xmp_description_survives_emoji():
    assert read_xmp_description(save_photo(EMOJI_CAPTION)) == EMOJI_CAPTION


def test_iptc_declares_utf8_character_set():
    """Without the 1:90 ESC % G escape a reader may assume ISO 646"""
    info = IptcImagePlugin.getiptcinfo(save_photo(EMOJI_CAPTION))
    assert info[(1, 90)] == b"\x1b\x25\x47"


def test_all_three_metadata_blocks_coexist():
    """EXIF, XMP and IPTC are written in one save and must not displace"""
    image = save_photo("Snack time")
    assert piexif.load(image.info["exif"])["0th"][piexif.ImageIFD.ImageDescription]
    assert read_xmp_description(image) == "Snack time"
    assert read_iptc_caption(image) == "Snack time"


def test_exif_image_description_written_when_ascii():
    """ImageDescription is ASCII-safe here, and some tools still read it"""
    exif = piexif.load(save_photo("Snack time").info["exif"])
    assert exif["0th"][piexif.ImageIFD.ImageDescription] == b"Snack time"


def test_exif_image_description_omitted_when_not_ascii():
    """Writing UTF-8 to an ASCII field is what produced the mojibake"""
    exif = piexif.load(save_photo(EMOJI_CAPTION).info["exif"])
    assert piexif.ImageIFD.ImageDescription not in exif["0th"]


def test_exif_image_description_cleared_when_source_has_a_stale_one():
    """Re-saving a file this tool wrote before must not keep the mojibake

    build_exif_bytes seeds itself from the source image, so a photo carrying
    the old UTF-8-in-an-ASCII-field value has to have it removed, not merely
    left unwritten.
    """
    stale = Image.new("RGB", (8, 8), "red")
    buf = io.BytesIO()
    stale.save(
        buf,
        "JPEG",
        exif=piexif.dump(
            {
                "0th": {
                    piexif.ImageIFD.ImageDescription: EMOJI_CAPTION.encode("utf-8")
                },
                "Exif": {},
            }
        ),
    )
    stale_bytes = buf.getvalue()
    assert piexif.ImageIFD.ImageDescription in piexif.load(stale_bytes)["0th"]

    rebuilt = piexif.load(build_exif_bytes(stale_bytes, CREATED_AT, EMOJI_CAPTION))
    assert piexif.ImageIFD.ImageDescription not in rebuilt["0th"]


def test_exif_timestamps_still_written_without_a_comment():
    """An uncaptioned photo keeps its dates and gains no caption blocks"""
    image = save_photo(None)
    exif = piexif.load(image.info["exif"])
    assert exif["Exif"][piexif.ExifIFD.DateTimeOriginal] == b"2026:07:30 17:44:01"
    assert "xmp" not in image.info
    assert IptcImagePlugin.getiptcinfo(image) is None


def test_xmp_escapes_markup_in_the_caption():
    """A note containing & or < must not break the packet"""
    caption = "Fish & chips <yum>"
    assert read_xmp_description(save_photo(caption)) == caption


def test_iptc_truncates_an_over_long_caption_on_a_character_boundary():
    """IPTC's 2000-byte cap is hard; the XMP copy keeps the full text"""
    caption = "💦" * 800  # 3200 bytes UTF-8
    image = save_photo(caption)
    embedded = read_iptc_caption(image)

    assert len(embedded.encode("utf-8")) <= IPTC_CAPTION_MAX_BYTES
    assert caption.startswith(embedded)  # a clean prefix, no partial character
    assert read_xmp_description(image) == caption  # nothing lost overall


def test_iptc_segment_length_matches_its_contents():
    """A wrong APP13 length silently corrupts every segment after it"""
    segment = build_iptc_bytes(EMOJI_CAPTION)
    assert segment[:2] == b"\xff\xed"
    assert struct.unpack(">H", segment[2:4])[0] == len(segment) - 2


@pytest.mark.parametrize("caption", ["odd", "even!"])
def test_iptc_resource_data_is_padded_to_an_even_length(caption):
    """The Photoshop IRB requires even-length resource data"""
    segment = build_iptc_bytes(caption)
    resource = segment[4 + len(b"Photoshop 3.0\x00") :]
    declared = struct.unpack(">I", resource[8:12])[0]
    assert len(resource) - 12 == declared + (declared % 2)


@pytest.fixture(name="video")
def video_fixture(tmp_path):
    """A small MP4 laid out the way Brightwheel's are: moov ahead of mdat

    That ordering is the case worth testing -- captioning grows moov, which
    shifts mdat and invalidates the stco chunk offsets pointing into it.
    Generated rather than committed so there is no binary in the repo, and
    skipped where ffmpeg is absent since it is only needed to build fixtures.
    """
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg is needed to generate the sample video")
    destination = tmp_path / "video.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=1:size=64x64:rate=10",
            "-movflags",
            "+faststart",
            str(destination),
        ],
        check=True,
    )
    return destination


def test_video_caption_survives_emoji(video):
    write_video_caption(str(video), EMOJI_CAPTION)
    assert MP4(str(video))["\xa9cmt"] == [EMOJI_CAPTION]


def test_video_caption_keeps_the_stream_playable(video):
    """Growing moov shifts mdat, so the stco chunk offsets must be rewritten

    Fully decoded rather than just reparsed: stale offsets still leave an
    atom tree that reads back cleanly, and it is the frames that come out
    wrong. Anything ffmpeg prints on stderr here is a decode error.
    """
    before = MP4(str(video)).info.length
    write_video_caption(str(video), EMOJI_CAPTION)
    assert MP4(str(video)).info.length == before

    decode = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(video), "-f", "null", "-"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert decode.returncode == 0, decode.stderr
    assert decode.stderr == ""


def test_video_caption_failure_is_not_fatal(tmp_path, capsys):
    """A file mutagen cannot parse is logged, not raised"""
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"not an mp4")
    write_video_caption(str(broken), EMOJI_CAPTION)
    assert "could not caption" in capsys.readouterr().err
