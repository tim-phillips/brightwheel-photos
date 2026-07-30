from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from brightwheel_photos.cli import build_media_path

LA = ZoneInfo("America/Los_Angeles")
OBJECT_ID = "6a6b8d62-7bab-202e-de28-621f5ca423db"


def parse(created_at):
    """Parse a created_at exactly as the CLI does"""
    return datetime.strptime(created_at, "%Y-%m-%dT%H:%M:%S.%f%z")


def test_build_media_path_format():
    created_at = parse("2026-07-30T17:44:01.695Z")
    assert (
        build_media_path(created_at, OBJECT_ID, tz=LA)
        == "20260730-104401_6a6b8d62-7bab-202e-de28-621f5ca423db"
    )


def test_build_media_path_uses_local_date_not_utc_date():
    """A late-afternoon local photo must not be filed under the next UTC day"""
    created_at = parse("2026-07-31T00:30:00.000Z")  # 2026-07-30 17:30 PDT
    assert created_at.astimezone(timezone.utc).strftime("%Y%m%d") == "20260731"
    assert build_media_path(created_at, OBJECT_ID, tz=LA).startswith("20260730-173000_")


def test_build_media_path_handles_standard_and_daylight_time():
    summer = parse("2026-07-30T17:44:01.695Z")  # PDT, UTC-7
    winter = parse("2026-03-06T16:33:26.000Z")  # PST, UTC-8
    assert build_media_path(summer, OBJECT_ID, tz=LA).startswith("20260730-104401_")
    assert build_media_path(winter, OBJECT_ID, tz=LA).startswith("20260306-083326_")


def test_build_media_path_is_same_scheme_for_photos_and_videos():
    """Only the extension differs; the stem is built identically"""
    created_at = parse("2026-07-24T15:04:31.868Z")
    photo = build_media_path(created_at, "aaaaaaaa-0000-0000-0000-000000000001", tz=LA)
    video = build_media_path(created_at, "bbbbbbbb-0000-0000-0000-000000000002", tz=LA)
    assert photo.split("_")[0] == video.split("_")[0] == "20260724-080431"


def test_build_media_path_distinguishes_same_second_activities():
    """created_at alone collides; the object_id carries the uniqueness"""
    created_at = parse("2026-07-24T15:04:31.868Z")
    first = build_media_path(created_at, "aaaaaaaa-0000-0000-0000-000000000001", tz=LA)
    second = build_media_path(created_at, "bbbbbbbb-0000-0000-0000-000000000002", tz=LA)
    assert first != second
