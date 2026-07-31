"""Tests for which moment a photo is stamped with, and how it is written

Two separate faults are covered here. The first is that timestamps came from
`created_at`, when a teacher uploaded the media, rather than `event_date`, the
moment it documents. The second is that they were normalised to UTC and
declared `+00:00`, which encodes the right instant but reads as the wrong
wall clock in any tool that ignores the offset tag.

The offsets are pinned to a fixed zone rather than the machine's, so the
assertions mean the same thing wherever they run.
"""

import io
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import piexif
import pytest
from PIL import Image

from brightwheel_photos.cli import activity_datetime, build_exif_bytes, exif_offset

LA = ZoneInfo("America/Los_Angeles")


def activity(event_date, created_at, note=None):
    """A minimal activity carrying the two timestamps that matter"""
    return {"event_date": event_date, "created_at": created_at, "note": note}


def jpeg():
    """A small JPEG with no EXIF of its own, as Brightwheel serves them"""
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(buf, "JPEG")
    buf.seek(0)
    return Image.open(buf)


def exif_of(moment, comment=None, tz=LA):
    return piexif.load(build_exif_bytes(jpeg(), moment, comment, tz=tz))


def test_the_event_time_is_used_not_the_upload_time():
    """The archive should record when the moment happened"""
    a = activity("2026-06-05T17:40:00.000Z", "2026-06-09T20:25:40.856Z")
    assert activity_datetime(a) == datetime(2026, 6, 5, 17, 40, tzinfo=timezone.utc)


def test_a_four_day_upload_delay_does_not_move_the_photo():
    """The worst real case in the feed: logged 06-05, uploaded 06-09"""
    a = activity("2026-06-05T17:40:00.000Z", "2026-06-09T20:25:40.856Z")
    exif = exif_of(activity_datetime(a))
    assert exif["Exif"][piexif.ExifIFD.DateTimeOriginal] == b"2026:06:05 10:40:00"


def test_timestamps_are_local_wall_clock_not_utc():
    """DateTimeOriginal is the clock where the picture was taken"""
    moment = datetime(2026, 6, 9, 20, 25, 40, tzinfo=timezone.utc)  # 13:25 PDT
    exif = exif_of(moment)
    stamp = b"2026:06:09 13:25:40"
    assert exif["Exif"][piexif.ExifIFD.DateTimeOriginal] == stamp
    assert exif["Exif"][piexif.ExifIFD.DateTimeDigitized] == stamp
    assert exif["0th"][piexif.ImageIFD.DateTime] == stamp


def test_an_evening_photo_keeps_its_own_date():
    """The 16% case: after ~17:00 local, UTC rolls onto the next day

    A Monday pickup photo was being stamped Tuesday. This is the assertion
    that fails if anyone reintroduces the UTC conversion.
    """
    moment = datetime(2026, 7, 28, 0, 5, 0, tzinfo=timezone.utc)  # Mon 17:05 PDT
    exif = exif_of(moment)
    assert exif["Exif"][piexif.ExifIFD.DateTimeOriginal] == b"2026:07:27 17:05:00"


def test_offset_tags_name_the_real_zone():
    moment = datetime(2026, 6, 9, 20, 25, 40, tzinfo=timezone.utc)
    exif = exif_of(moment)
    assert exif["Exif"][piexif.ExifIFD.OffsetTimeOriginal] == b"-07:00"
    assert exif["Exif"][piexif.ExifIFD.OffsetTimeDigitized] == b"-07:00"
    assert exif["Exif"][piexif.ExifIFD.OffsetTime] == b"-07:00"


def test_offset_follows_daylight_saving():
    """The zone is not a constant; PST and PDT differ by an hour"""
    summer = datetime(2026, 6, 9, 20, 25, 40, tzinfo=timezone.utc)
    winter = datetime(2026, 1, 9, 20, 25, 40, tzinfo=timezone.utc)
    assert exif_of(summer)["Exif"][piexif.ExifIFD.OffsetTimeOriginal] == b"-07:00"
    assert exif_of(winter)["Exif"][piexif.ExifIFD.OffsetTimeOriginal] == b"-08:00"


def test_the_unwritable_time_zone_offset_tag_is_left_alone():
    """0x882A is an integer tag that used to be given a string

    "+00:00" was stored as its six ASCII codepoints and read back as an
    offset of 43 hours. It cannot be corrected in place either: piexif types
    the tag as an unsigned Long, so no negative zone can be written through
    it. The offset lives in the OffsetTime* tags instead.
    """
    moment = datetime(2026, 6, 9, 20, 25, 40, tzinfo=timezone.utc)
    exif = exif_of(moment)
    assert piexif.ImageIFD.TimeZoneOffset not in exif["0th"]
    assert exif["Exif"][piexif.ExifIFD.OffsetTimeOriginal] == b"-07:00"


def test_the_instant_survives_the_round_trip():
    """Local time plus offset must still describe the moment we were given"""
    moment = datetime(2026, 6, 9, 20, 25, 40, tzinfo=timezone.utc)
    exif = exif_of(moment)
    stamp = exif["Exif"][piexif.ExifIFD.DateTimeOriginal].decode()
    off = exif["Exif"][piexif.ExifIFD.OffsetTimeOriginal].decode()
    parsed = datetime.strptime(stamp + off, "%Y:%m:%d %H:%M:%S%z")
    assert parsed == moment


@pytest.mark.parametrize(
    "tz,expected",
    [
        (timezone.utc, "+00:00"),
        (ZoneInfo("Asia/Kolkata"), "+05:30"),
        (ZoneInfo("America/Los_Angeles"), "-07:00"),
    ],
)
def test_exif_offset_formats_half_hour_and_negative_zones(tz, expected):
    """+HH:MM, including zones that are not a whole number of hours"""
    moment = datetime(2026, 6, 9, 20, 25, 40, tzinfo=timezone.utc)
    assert exif_offset(moment.astimezone(tz)) == expected


def test_comment_is_still_written():
    """The caption path is untouched by any of this"""
    moment = datetime(2026, 6, 9, 20, 25, 40, tzinfo=timezone.utc)
    exif = exif_of(moment, comment="Snack time")
    assert exif["0th"][piexif.ImageIFD.ImageDescription] == b"Snack time"
