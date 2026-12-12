import re
from io import BytesIO

from PIL import Image, ImageOps

from .errors import Problem

FILE_LIMIT = 16 * 1024 * 1024
WORKSPACE_LIMIT = 128 * 1024 * 1024
VISION_PIXEL_LIMIT = 32_000_000
VISION_SIZE = (1280, 1280)
IMAGE_TYPES = {"image/jpeg", "image/png"}
MEDIA_TYPES = {
    "image/jpeg": (0, b"\xff\xd8\xff"),
    "image/png": (0, b"\x89PNG\r\n\x1a\n"),
    "video/mp4": (4, b"ftyp"),
    "video/webm": (0, b"\x1a\x45\xdf\xa3"),
}


def validate_media_type(content_type: str) -> None:
    if content_type not in MEDIA_TYPES:
        raise Problem(415, "unsupported_media", "Choose a JPEG, PNG, MP4, or WebM file.")


def validate_signature(content_type: str, data: bytes) -> None:
    offset, signature = MEDIA_TYPES[content_type]
    if not data.startswith(signature, offset):
        raise Problem(415, "invalid_media", "The contents do not match the file type.")


def prepare_vision_image(data: bytes) -> bytes:
    try:
        with Image.open(BytesIO(data), formats=["JPEG", "PNG"]) as source:
            if source.width * source.height > VISION_PIXEL_LIMIT:
                raise Problem(413, "image_dimensions_too_large", "Choose an image below 32 megapixels for AI suggestions.")
            source.thumbnail(VISION_SIZE)
            ImageOps.exif_transpose(source, in_place=True)
            pixels = source.convert("RGBA")
            image = Image.new("RGB", pixels.size, "white")
            image.paste(pixels, mask=pixels.getchannel("A"))
            output = BytesIO()
            image.save(output, format="JPEG", quality=85)
            return output.getvalue()
    except Image.DecompressionBombError as exc:
        raise Problem(413, "image_dimensions_too_large", "Choose an image below 32 megapixels for AI suggestions.") from exc
    except (OSError, ValueError) as exc:
        raise Problem(422, "unreadable_image", "This image could not be read. Try exporting it again as JPEG or PNG.") from exc
def byte_range(header: str, size: int) -> tuple[int, int] | None:
    match = re.fullmatch(r"bytes=([0-9]{0,18})-([0-9]{0,18})", header)
    if not match or not any(match.groups()):
        return None
    first, last = match.groups()
    if not first:
        length = int(last)
        return (max(0, size - length), size - 1) if length else None
    start = int(first)
    end = min(size - 1, int(last)) if last else size - 1
    return (start, end) if start <= end else None
