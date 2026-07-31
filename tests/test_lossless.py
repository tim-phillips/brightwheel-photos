"""Tests that a downloaded photo reaches disk byte for byte

The CLI used to decode each JPEG and re-save it through Pillow, which
re-compressed an already lossy file. These tests pin the replacement: the
response body is written out verbatim and the EXIF spliced into the byte
stream, leaving the compressed image data untouched.
"""

import io
from datetime import datetime, timezone

import piexif
from PIL import Image

from brightwheel_photos.metadata import write_photo

CREATED_AT = datetime(2026, 7, 30, 17, 44, 1, tzinfo=timezone.utc)


def make_jpeg(exif=None, **save_kwargs):
    """Builds a JPEG with some detail in it, as raw bytes

    A flat colour compresses to almost nothing and survives a re-encode
    unchanged, which would hide exactly the loss these tests look for. The
    pixel noise here gives the encoder something to actually throw away.
    """
    image = Image.new("RGB", (64, 64))
    image.putdata(
        [
            (x * 7 % 256, y * 13 % 256, (x + y) * 3 % 256)
            for y in range(64)
            for x in range(64)
        ]
    )
    buf = io.BytesIO()
    if exif is not None:
        save_kwargs["exif"] = exif
    image.save(buf, "JPEG", quality=95, subsampling=0, **save_kwargs)
    return buf.getvalue()


def scan_data(jpeg_bytes):
    """Returns everything from the start of scan onwards

    This is the entropy coded image data. Metadata lives in the segments
    ahead of it, so a writer that only touches metadata leaves this identical.
    """
    return jpeg_bytes[jpeg_bytes.index(b"\xff\xda") :]


def write(tmp_path, jpeg_bytes, comment=None, name="photo.jpg"):
    """Writes a photo the way the CLI does and returns the path"""
    path = tmp_path / name
    write_photo(str(path), jpeg_bytes, CREATED_AT, comment)
    return path


def test_image_data_is_untouched(tmp_path):
    """The compressed image data on disk matches what was downloaded"""
    original = make_jpeg()
    written = write(tmp_path, original).read_bytes()
    assert scan_data(written) == scan_data(original)


def test_pixels_are_identical(tmp_path):
    """Decoding the written file gives back the exact original pixels"""
    original = make_jpeg()
    written = write(tmp_path, original)
    assert Image.open(written).tobytes() == Image.open(io.BytesIO(original)).tobytes()


def test_chroma_subsampling_is_preserved(tmp_path):
    """4:4:4 chroma survives -- a Pillow re-save would drop it to 4:2:0"""
    from PIL.JpegImagePlugin import get_sampling

    written = write(tmp_path, make_jpeg())
    assert get_sampling(Image.open(written)) == 0


def test_dates_are_written(tmp_path):
    """The created date lands in the EXIF the spliced file carries"""
    written = write(tmp_path, make_jpeg())
    exif = piexif.load(str(written))
    stamp = b"2026:07:30 17:44:01"
    assert exif["0th"][piexif.ImageIFD.DateTime] == stamp
    assert exif["Exif"][piexif.ExifIFD.DateTimeOriginal] == stamp
    assert exif["Exif"][piexif.ExifIFD.DateTimeDigitized] == stamp


def test_comment_is_written(tmp_path):
    """A note lands in ImageDescription"""
    written = write(tmp_path, make_jpeg(), comment="Snack time")
    exif = piexif.load(str(written))
    assert exif["0th"][piexif.ImageIFD.ImageDescription] == b"Snack time"


def test_existing_exif_is_preserved(tmp_path):
    """EXIF already on the file survives, with the dates layered over it

    Brightwheel's renditions arrive stripped, so this is the path that does
    not normally run -- but build_exif_bytes reads the incoming EXIF, and a
    reader that silently dropped it would be a quiet way to lose camera data.
    """
    make = piexif.dump({"0th": {piexif.ImageIFD.Make: b"Contax"}, "Exif": {}})
    written = write(tmp_path, make_jpeg(exif=make))
    exif = piexif.load(str(written))
    assert exif["0th"][piexif.ImageIFD.Make] == b"Contax"
    assert exif["0th"][piexif.ImageIFD.DateTime] == b"2026:07:30 17:44:01"


def test_no_comment_writes_no_description(tmp_path):
    """An uncaptioned photo gets dates but no ImageDescription"""
    written = write(tmp_path, make_jpeg(), comment=None)
    exif = piexif.load(str(written))
    assert piexif.ImageIFD.ImageDescription not in exif["0th"]
    assert exif["0th"][piexif.ImageIFD.DateTime] == b"2026:07:30 17:44:01"


def test_file_size_is_not_reduced(tmp_path):
    """The written file is the original plus EXIF, not a smaller re-encode"""
    original = make_jpeg()
    written = write(tmp_path, original).read_bytes()
    assert len(written) >= len(original)


def make_non_jpeg():
    """Stands in for the HEIC one activity serves under a .png extension"""
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(buf, "PNG")
    return buf.getvalue()


def test_non_jpeg_is_saved_untouched(tmp_path, capsys):
    """A non-JPEG keeps its bytes exactly, rather than being spliced into

    Splicing APP segments after byte two assumes JPEG structure. Doing it to
    anything else rewrites the file's header, so the guard has to come before
    the splice, not just before piexif.
    """
    original = make_non_jpeg()
    written = write(tmp_path, original, comment="Water table").read_bytes()

    assert written == original
    assert "not a JPEG" in capsys.readouterr().err


def test_non_jpeg_does_not_abort_the_run(tmp_path):
    """piexif raises without an SOI marker; one odd file must not end the run"""
    write(tmp_path, make_non_jpeg(), comment="Water table")
