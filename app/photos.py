"""Photo handling: resize, re-encode as JPEG, and drop all metadata (EXIF GPS can reveal a house)."""

import io
import uuid

from PIL import Image, ImageOps, UnidentifiedImageError

from .config import get_settings

MAX_SIDE = 1600


class PhotoError(ValueError):
    pass


def save_photo(data: bytes) -> str:
    s = get_settings()
    if len(data) > s.max_photo_bytes:
        raise PhotoError("That photo is too large. Please use one under 10 MB.")
    try:
        img = Image.open(io.BytesIO(data))
        img = ImageOps.exif_transpose(img)  # keep phone photos upright before dropping EXIF
    except (UnidentifiedImageError, OSError):
        raise PhotoError("We couldn't read that file. Please choose a JPEG or PNG photo.")
    img = img.convert("RGB")
    img.thumbnail((MAX_SIDE, MAX_SIDE))
    s.upload_dir.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}.jpg"
    # A fresh image object with only pixel data: no EXIF, no XMP, no ICC.
    clean = Image.new("RGB", img.size)
    clean.paste(img)
    clean.save(s.upload_dir / name, "JPEG", quality=85, optimize=True)
    return name


def delete_photo(name: str | None) -> None:
    if name:
        (get_settings().upload_dir / name).unlink(missing_ok=True)
