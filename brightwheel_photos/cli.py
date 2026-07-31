#!/usr/bin/env python3

import argparse
import json
from datetime import datetime
import io
import os
import sys
from urllib.parse import urlparse
import piexif
from PIL import Image
import requests
from dotenv import load_dotenv


def main():
    """Runs brightwheel_photos cli"""
    # Load environment variables from .env file
    load_dotenv()
    
    parser = argparse.ArgumentParser(description="Download photos from Brightwheel")
    parser.add_argument(
        "--email", 
        default=os.getenv("BRIGHTWHEEL_EMAIL"),
        help="email used for Brightwheel account (or set BRIGHTWHEEL_EMAIL in .env)"
    )
    parser.add_argument(
        "--password", 
        default=os.getenv("BRIGHTWHEEL_PASSWORD"),
        help="password used for Brightwheel account (or set BRIGHTWHEEL_PASSWORD in .env)"
    )
    parser.add_argument(
        "--directory", 
        default=os.getenv("BRIGHTWHEEL_DIRECTORY", "./photos"),
        help="directory in which to save the photos (or set BRIGHTWHEEL_DIRECTORY in .env)"
    )
    parser.add_argument(
        "--student-id", 
        default=os.getenv("BRIGHTWHEEL_STUDENT_ID"),
        help="Brightwheel student ID (or set BRIGHTWHEEL_STUDENT_ID in .env)"
    )
    parser.add_argument("--since", help="Skip any photos before a given YYYY-MM-DD")
    parser.add_argument("--before", help="Skip any photos after a given YYYY-MM-DD")
    parser.add_argument(
        "--skip-existing",
        action="store_true",
        help="Skip any existing photos or videos",
    )
    args = parser.parse_args()
    
    # Validate required credentials
    if not args.email:
        print("Error: Email is required. Provide via --email or BRIGHTWHEEL_EMAIL in .env", file=sys.stderr)
        sys.exit(1)
    if not args.password:
        print("Error: Password is required. Provide via --password or BRIGHTWHEEL_PASSWORD in .env", file=sys.stderr)
        sys.exit(1)
    if not args.directory:
        print("Error: Directory is required. Provide via --directory or BRIGHTWHEEL_DIRECTORY in .env", file=sys.stderr)
        sys.exit(1)

    os.makedirs(args.directory, exist_ok=True)
    with requests.Session() as s:
        try:
            twofacode = trigger_2fa(s, args.email, args.password)
            login(s, args.email, args.password, twofacode)
        except requests.HTTPError as err:
            if [err.response.status_code == 401]:
                print("Login failed", file=sys.stderr)
                sys.exit(1)
        # try to find student_id if not provided
        student_id = args.student_id
        if not student_id:
            students = find_students(s)
            if len(students) > 1:
                print("Multiple students detected: pick one", file=sys.stderr)
                for student in students:
                    print(
                        "{} {} {}".format(
                            student["object_id"],
                            student["first_name"],
                            student["last_name"],
                            file=sys.stderr,
                        )
                    )
                sys.exit(1)
            student_id = students[0]["object_id"]

        # find and save all photos for the student
        try:
            with open(f"student-{student_id}-activities.jsonl", "w") as raw_fh:
                for activity in find_activities(s, student_id, args.since):
                    json.dump(activity, raw_fh)
                    raw_fh.write("\n")
                    # Skip if less than since argument
                    if args.since:
                        event_date = datetime.strptime(activity["event_date"][0:10], "%Y-%m-%d")
                        since = datetime.strptime(args.since, "%Y-%m-%d")
                        if event_date < since:
                            continue

                    # Skip if greater than before argument
                    if args.before:
                        event_date = datetime.strptime(activity["event_date"][0:10], "%Y-%m-%d")
                        before = datetime.strptime(args.before, "%Y-%m-%d")
                        if event_date > before:
                            continue

                    if activity["media"] is not None:
                        url = activity["media"]["image_url"]
                        path = urlparse(url).path.split("/")[-1][:-4]
                        event_at = activity_datetime(activity)
                        if args.skip_existing is True and os.path.isfile(
                            f"{args.directory}/{path}.jpg"
                        ):
                            print(
                                f"skipping download of photo {event_at}, file exists already"
                            )
                            continue

                        # grab it
                        r = s.get(url)
                        image = Image.open(io.BytesIO(r.content))
                        comment = activity["note"]
                        exif = build_exif_bytes(image, event_at, comment)
                        image.save(
                            "{directory}/{path}.jpg".format(
                                directory=args.directory, path=path
                            ),
                            exif=exif,
                        )
                        print(f"downloaded photo from {event_at}")
                    elif activity["video_info"] is not None:
                        url = activity["video_info"]["downloadable_url"]
                        path = urlparse(url).path.split("/")[-1][:-4]
                        event_at = activity_datetime(activity)
                        if args.skip_existing is True and os.path.isfile(
                            f"{args.directory}/{path}.mp4"
                        ):
                            print(
                                f"skipping download of video {event_at}, file exists already"
                            )
                            continue

                        # grab it -- for some reason we need to use a new session to
                        # get the video content; using the existing session results
                        # in a permission denied error
                        with requests.Session() as vs:
                            r = vs.get(url, stream=True)
                            with open(
                                "{directory}/{path}.mp4".format(
                                    directory=args.directory, path=path
                                ),
                                "wb",
                            ) as f:
                                for chunk in r.iter_content(chunk_size=128):
                                    f.write(chunk)
                                print(f"downloaded video from {event_at} from {url}")
        except KeyboardInterrupt:
            print("\nDownload interrupted by user. Exiting gracefully.", file=sys.stderr)
            sys.exit(130)  # Standard exit code for SIGINT


def trigger_2fa(s, email, password):
    """Trigger sending the 2FA login code"""
    login_data = {"user": {"email": email, "password": password}}
    headers = {
        "Accept": "application/json, text/plain, */*",
        "Sec-Fetch-Site": "same-origin",
        "Accept-Language": "en",
        "Accept-Encoding": "gzip, deflate, br",
        "Sec-Fetch-Mode": "cors",
        "Host": "schools.mybrightwheel.com",
        "Origin": "https://schools.mybrightwheel.com",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.5.2 Safari/605.1.15",
        "Referer": "https://schools.mybrightwheel.com/sign-in",
        "Sec-Fetch-Dest": "empty",
        "X-Client-Name": "web",
        "X-Client-Version": "225",
    }
    r = s.post(
        "https://schools.mybrightwheel.com/api/v1/sessions/start",
        headers=headers,
        json=login_data,
    )
    r.raise_for_status()
    data = r.json()
    if data["2fa_required"] == True:
        print(f'2FA required, code sent to {data["2fa_code_sent_to"][0]}')
        twofacode = input("Enter 2FA code: ")
        return twofacode
    return None


def login(s, email, password, twofacode=None):
    """Login to Brightwheel and update the given requests session"""
    # login
    login_data = {"user": {"email": email, "password": password}}
    if not twofacode is None:
        login_data["2fa_code"] = twofacode

    headers = {
        "Accept": "application/json, text/plain, */*",
        "Sec-Fetch-Site": "same-origin",
        "Accept-Language": "en",
        "Accept-Encoding": "gzip, deflate, br",
        "Sec-Fetch-Mode": "cors",
        "Host": "schools.mybrightwheel.com",
        "Origin": "https://schools.mybrightwheel.com",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.5.2 Safari/605.1.15",
        "Referer": "https://schools.mybrightwheel.com/sign-in",
        "X-Client-Name": "web",
        "X-Client-Version": "225",
    }
    r = s.post(
        "https://schools.mybrightwheel.com/api/v1/sessions",
        headers=headers,
        json=login_data,
    )
    r.raise_for_status()
    csrf_token = r.json()["csrf"]
    headers["X-CSRF-Token"] = csrf_token
    s.headers.update(headers)


def find_students(s):
    """Returns a list of all students associated with the account"""
    headers = {"Accept": "application/json"}
    r = s.get("https://schools.mybrightwheel.com/api/v1/users/me", headers=headers)
    r.raise_for_status()
    guardian_id = r.json()["object_id"]

    r = s.get(
        "https://schools.mybrightwheel.com/api/v1/guardians/{}/students".format(
            guardian_id
        )
    )
    return [record["student"] for record in r.json()["students"]]


def find_activities(s, student_id, arg_since=None):
    """Generator that returns all activities for the given student"""
    since = datetime.strptime(arg_since, "%Y-%m-%d") if arg_since else None
    page_size = 10
    params = {
        "page_size": page_size,
        "include_parent_actions": "true",
    }
    page = 0

    while True:
        params["page"] = page
        params["offset"] = page * page_size
        r = s.get(
            "https://schools.mybrightwheel.com/api/v1/students/{}/activities".format(
                student_id
            ),
            params=params,
        )
        data = r.json()
        activities = data["activities"]
        if len(activities) <= 0:
            break

        for activity in activities:
            if since:
                # the activity log is in chronological order, once we've found an old one we can exit
                event_date = datetime.strptime(activity["event_date"][0:10], "%Y-%m-%d")
                if event_date < since:
                    return
            yield activity
        page += 1


def activity_datetime(activity):
    """Returns the moment an activity documents, as an aware datetime

    This is `event_date`, the time the activity is logged for -- not
    `created_at`, which is when a teacher got around to uploading it. The two
    are usually close but often are not: across a full feed roughly half the
    media trails its event by more than an hour, some by days, and a twentieth
    lands on a different calendar day entirely.

    `event_date` is also what --since and --before already filter on, so
    reading it here keeps the filter, the filename and the EXIF in agreement.
    """
    return datetime.strptime(activity["event_date"], "%Y-%m-%dT%H:%M:%S.%f%z")


def exif_offset(moment):
    """Formats a moment's UTC offset the way EXIF spells it, as +HH:MM"""
    total_minutes = int(moment.utcoffset().total_seconds()) // 60
    sign = "-" if total_minutes < 0 else "+"
    hours, minutes = divmod(abs(total_minutes), 60)
    return "{}{:02d}:{:02d}".format(sign, hours, minutes)


def build_exif_bytes(image, event_date, comment, tz=None):
    """Given an image, the moment it documents, and a comment, builds EXIF

    Timestamps are written as local wall clock with the offset alongside,
    which is what DateTimeOriginal means -- the reading on the clock where the
    picture was taken. Normalising to UTC and declaring +00:00 encodes the
    same instant but asserts the photo was taken in the UTC zone, and any
    reader that ignores the offset tag then shows a time 7-8 hours out. That
    matters here because the feed clusters around pickup time, so in UTC about
    a sixth of it rolls past midnight onto the following date.

    `tz` overrides the system zone, which exists so tests are not
    machine-dependent. build_media_path takes the same argument for the same
    reason, and the two must agree or the filename and the metadata will
    disagree about what day a photo belongs to.
    """
    local = event_date.astimezone(tz)
    exif_date_colons = local.strftime("%Y:%m:%d %H:%M:%S")
    exif_offset_local = exif_offset(local)
    try:
        exif = piexif.load(image.info["exif"])
    except KeyError:
        exif = {"0th": {}, "Exif": {}}
    exif["0th"][piexif.ImageIFD.DateTime] = exif_date_colons.encode("utf-8")
    # TimeZoneOffset (0x882A) is deliberately not written. It is an integer
    # count of hours, so the "+00:00" string this used to carry was stored as
    # six numbers -- the ASCII codepoints -- and read back as an offset of 43
    # hours. It cannot be written correctly either: piexif types the tag as an
    # unsigned Long, so no zone west of Greenwich fits in it. The offset
    # belongs in the OffsetTime* tags below, which are ASCII and hold it
    # exactly, including zones that are not a whole number of hours.
    exif["Exif"][piexif.ExifIFD.OffsetTime] = exif_offset_local.encode("utf-8")

    exif["Exif"][piexif.ExifIFD.DateTimeOriginal] = exif_date_colons.encode("utf-8")
    exif["Exif"][piexif.ExifIFD.OffsetTimeOriginal] = exif_offset_local.encode("utf-8")

    exif["Exif"][piexif.ExifIFD.DateTimeDigitized] = exif_date_colons.encode("utf-8")
    exif["Exif"][piexif.ExifIFD.OffsetTimeDigitized] = exif_offset_local.encode("utf-8")

    if comment:
        exif["0th"][piexif.ImageIFD.ImageDescription] = comment.encode("utf-8")
    return piexif.dump(exif)


if __name__ == "__main__":
    main()
