"""Embedding activity notes and timestamps into downloaded media files

An activity note is a caption -- "Water table💦", "Lunch: organic homemade
Vietnamese Pho Soup" -- and it should travel inside the media file so it shows
up wherever the library is opened rather than only in the archived JSONL.

Photos carry the caption three times over, because no single field is both
well specified and widely read:

  - XMP dc:description, the modern canonical copy, UTF-8 by definition
  - IPTC IIM 2:120 Caption-Abstract, which older tools read
  - EXIF ImageDescription, but only when the caption is pure ASCII

Videos carry it in the MP4 ©cmt atom.
"""

from datetime import timezone
import struct
import sys
from xml.sax.saxutils import escape

from mutagen import MutagenError
from mutagen.mp4 import MP4
import piexif

# IPTC caps Caption-Abstract at 2000 bytes. Today's longest note on a photo or
# video is 1193, but a note is free text -- one on a non-media activity already
# reaches 1991 -- and the cap is a hard one, so the payload is trimmed rather
# than written out of spec. Nothing is lost: the XMP copy has no length limit
# and always carries the caption in full.
IPTC_CAPTION_MAX_BYTES = 2000

# What identifies an APP1 segment as XMP rather than EXIF, NUL terminated
XMP_NAMESPACE_HEADER = b"http://ns.adobe.com/xap/1.0/\x00"

# Start of Image, the two bytes every JPEG opens with
JPEG_SOI = b"\xff\xd8"


def build_iptc_bytes(comment):
    """Builds a JPEG APP13 segment carrying the comment as IPTC IIM 2:120

    Caption-Abstract is the field photo software actually surfaces as the
    caption -- Apple Photos, Lightroom, Bridge and Photo Mechanic all import
    it -- so it is written alongside the XMP copy for older tools.

    piexif is EXIF-only and Pillow has no IPTC writer, but the segment is
    small enough to assemble directly: a Photoshop image resource block
    holding two IIM datasets, handed to Image.save(extra=...). IIM predates
    Unicode and a reader assumes ISO 646 unless told otherwise, so dataset
    1:90 carries the ESC % G escape that declares the rest UTF-8.
    """
    payload = comment.encode("utf-8")
    if len(payload) > IPTC_CAPTION_MAX_BYTES:
        payload = payload[:IPTC_CAPTION_MAX_BYTES]
        while payload:
            try:
                payload.decode("utf-8")
                break
            except UnicodeDecodeError:
                # the cut landed mid-character; back off to a boundary
                payload = payload[:-1]

    # 1:90 CodedCharacterSet, then 2:120 Caption-Abstract
    datasets = b"\x1c\x01\x5a" + struct.pack(">H", 3) + b"\x1b\x25\x47"
    datasets += b"\x1c\x02\x78" + struct.pack(">H", len(payload)) + payload

    resource = (
        b"8BIM"
        + struct.pack(">H", 0x0404)  # 0x0404 is the IPTC-NAA resource
        + b"\x00\x00"  # empty Pascal name, padded to an even length
        + struct.pack(">I", len(datasets))
        + datasets
    )
    if len(datasets) % 2:
        resource += b"\x00"  # resource data is padded to an even length too

    body = b"Photoshop 3.0\x00" + resource
    return b"\xff\xed" + struct.pack(">H", len(body) + 2) + body


def build_xmp_bytes(comment):
    """Builds a JPEG APP1 segment carrying the comment as XMP dc:description

    dc:description is the modern canonical caption, and the copy a reader
    should prefer when it and IPTC disagree. Unlike IPTC there is no length
    limit and no character set to declare -- XMP is UTF-8 throughout.

    Returns a whole segment rather than a bare packet so it splices into the
    byte stream the same way build_iptc_bytes does. The namespace URI and its
    terminating NUL are what mark an APP1 as XMP rather than EXIF.
    """
    packet = (
        '<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about="" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/">'
        "<dc:description><rdf:Alt>"
        f'<rdf:li xml:lang="x-default">{escape(comment)}</rdf:li>'
        "</rdf:Alt></dc:description>"
        "</rdf:Description></rdf:RDF></x:xmpmeta>"
        '<?xpacket end="w"?>'
    ).encode("utf-8")
    body = XMP_NAMESPACE_HEADER + packet
    return b"\xff\xe1" + struct.pack(">H", len(body) + 2) + body


def write_video_caption(path, comment):
    """Writes the comment into a downloaded MP4's ©cmt atom

    mutagen edits the atom tree in place: it inserts the udta/meta/ilst chain
    into moov and rewrites the stco chunk offsets that growing moov
    invalidates. No re-encode, no external binary. The file must already be
    closed when this runs.

    A caption failure is not worth losing the download over, so it is logged
    and the run continues. The catch stays narrow so unrelated failures still
    surface.
    """
    try:
        video = MP4(path)
        video["\xa9cmt"] = [comment]
        video.save()
    except MutagenError as err:
        print(f"could not caption {path}: {err}", file=sys.stderr)


def build_exif_bytes(jpeg_bytes, created_date, comment):
    """Given JPEG bytes, a created date, and a comment, builds EXIF byte buffer

    Reads from the raw bytes rather than a decoded image so the caller never
    has to open the JPEG. piexif.load takes a JPEG byte string directly and
    returns empty IFDs when the file carries no EXIF, which is the usual case
    here -- Brightwheel's CDN renditions arrive stripped.
    """
    exif_date_utc_colons = created_date.astimezone(timezone.utc).strftime(
        "%Y:%m:%d %H:%M:%S"
    )
    exif_offset_utc = "+00:00"
    exif = piexif.load(jpeg_bytes)
    exif["0th"][piexif.ImageIFD.DateTime] = exif_date_utc_colons.encode("utf-8")
    exif["0th"][piexif.ImageIFD.TimeZoneOffset] = exif_offset_utc.encode("utf-8")
    exif["Exif"][piexif.ExifIFD.OffsetTime] = exif_offset_utc.encode("utf-8")

    exif["Exif"][piexif.ExifIFD.DateTimeOriginal] = exif_date_utc_colons.encode("utf-8")
    exif["Exif"][piexif.ExifIFD.OffsetTimeOriginal] = exif_offset_utc.encode("utf-8")

    exif["Exif"][piexif.ExifIFD.DateTimeDigitized] = exif_date_utc_colons.encode(
        "utf-8"
    )
    exif["Exif"][piexif.ExifIFD.OffsetTimeDigitized] = exif_offset_utc.encode("utf-8")

    if comment:
        # ImageDescription is specified as ASCII. Writing UTF-8 here round
        # trips through piexif but a conforming reader decodes it as Latin-1,
        # turning "Water table💦" into "Water tableð\x9f\x92¦". Emoji are
        # pervasive in these notes, so non-ASCII captions are left to the
        # IPTC and XMP copies, which are defined for them.
        try:
            exif["0th"][piexif.ImageIFD.ImageDescription] = comment.encode("ascii")
        except UnicodeEncodeError:
            # The tag is seeded from the source image, so declining to write
            # is not enough -- a file saved by an older version of this tool
            # still carries the mis-encoded value, and re-saving it would
            # preserve exactly the corruption this is meant to fix.
            exif["0th"].pop(piexif.ImageIFD.ImageDescription, None)
    return piexif.dump(exif)


def write_photo(path, image_bytes, created_date, comment):
    """Writes a downloaded photo to disk with its date and caption embedded

    The downloaded bytes are never decoded. Re-saving a JPEG through Pillow
    would re-compress an already lossy file -- on a sample Brightwheel photo
    that cost 54% of the file and dropped 4:4:4 chroma to 4:2:0 -- so the
    caption segments are spliced into the byte stream instead and the
    compressed image data is carried through untouched.

    IPTC and XMP go in directly after the SOI marker. EXIF is left to
    piexif.insert, which replaces an existing EXIF segment rather than
    appending a second one, and carries the spliced segments through.

    Not everything served here is a JPEG -- one activity returns a HEIC under
    a .png extension. Every step above assumes JPEG structure, and splicing
    segments into something else corrupts it, so a non-JPEG is written out
    plain. The file that lands is the untouched original, which is what a
    later HEIC-aware pass would want to read anyway.
    """
    if image_bytes[:2] != JPEG_SOI:
        with open(path, "wb") as f:
            f.write(image_bytes)
        print(
            f"saved {path} without metadata: not a JPEG "
            f"(magic {image_bytes[:12]!r})",
            file=sys.stderr,
        )
        return

    if comment:
        segments = build_xmp_bytes(comment) + build_iptc_bytes(comment)
        image_bytes = image_bytes[:2] + segments + image_bytes[2:]
    with open(path, "wb") as f:
        f.write(image_bytes)
    piexif.insert(build_exif_bytes(image_bytes, created_date, comment), path)
