"""Shared photo upload for students / teachers.

Files land under ``MEDIA_ROOT/photos/<students|teachers>/`` — one folder
per kind, created on demand. On save the file is renamed to
``<name>_<YYYYMMDD-HHMMSS>_<unique8><ext>`` (name first, then a
timestamp + unique token so two uploads can never collide), and the
relative path (``photos/students/...``) is what gets stored on the
record. The API exposes ``photoUrl`` as ``/media/<path>`` — the
frontend loads the image from the backend with that URL.
"""

import re
import uuid
from pathlib import Path

from django.conf import settings
from django.utils import timezone

ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
MAX_BYTES = 5 * 1024 * 1024
PHOTO_KINDS = ("students", "teachers", "website", "gallery", "branding", "applications")


def slugify_name(name):
    """Filesystem-safe stem that keeps unicode letters (Bengali names stay readable)."""
    stem = re.sub(r"[^\w]+", "-", str(name or "").strip().lower(), flags=re.UNICODE)
    stem = stem.strip("-")[:50] or "photo"
    return stem


def save_photo(uploaded_file, kind, display_name):
    """Validate, rename and store an uploaded image. Returns the relative path."""
    if kind not in PHOTO_KINDS:
        raise ValueError("Invalid photo folder.")
    filename = getattr(uploaded_file, "name", "") or ""
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError("Photo must be JPG, PNG or WEBP.")
    if getattr(uploaded_file, "size", 0) and uploaded_file.size > MAX_BYTES:
        raise ValueError("Photo must be under 5MB.")
    stamp = timezone.now().strftime("%Y%m%d-%H%M%S")
    token = uuid.uuid4().hex[:8]
    new_name = f"{slugify_name(display_name)}_{stamp}_{token}{ext}"
    folder = Path(settings.MEDIA_ROOT) / "photos" / kind
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / new_name
    with dest.open("wb+") as out:
        for chunk in uploaded_file.chunks():
            out.write(chunk)
    return f"photos/{kind}/{new_name}"


def photo_url(rel_path):
    """Public URL for a stored relative path ('' = none)."""
    rel = str(rel_path or "").strip().lstrip("/")
    if not rel:
        return ""
    base = str(getattr(settings, "MEDIA_URL", "media/")).strip("/") or "media"
    return f"/{base}/{rel}"


def delete_photo(rel_path):
    """Remove a previously stored photo file, if it still exists."""
    rel = str(rel_path or "").strip().lstrip("/")
    if not rel or ".." in Path(rel).parts:
        return
    try:
        target = Path(settings.MEDIA_ROOT) / rel
        if target.is_file():
            target.unlink()
    except OSError:
        pass
