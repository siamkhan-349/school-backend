"""Website image / brochure upload helpers.

Extends the shared photo pipeline (``core.photos``) with the website kinds.
Magic-byte validation replaces ``imghdr`` (removed in Python 3.13). Filenames
follow the same immutable ``<name>_<stamp>_<token>.<ext>`` scheme, so the
web server can cache uploads forever.

With Neon object storage enabled (AWS_* credentials — ``core.object_storage``)
the validated bytes go to the ``media`` bucket and the relative key is
returned, exactly as before. Without it, files land on ``MEDIA_ROOT`` disk as
always for laptop development.
"""

import uuid
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from core import object_storage
from core.photos import content_type_for, slugify_name

MARKS = {
    ".jpg": b"\xFF\xD8\xFF",
    ".jpeg": b"\xFF\xD8\xFF",
    ".png": b"\x89PNG",
    ".webp": b"RIFF",  # RIFF....WEBP — offset checked below
}
WEBSITE_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
MAX_IMAGE_BYTES = 3 * 1024 * 1024  # 3MB — website images, stricter than photos
MAX_BROCHURE_BYTES = 10 * 1024 * 1024  # 10MB PDF


def _magic_ok(head, ext):
    expected = MARKS.get(ext)
    if not expected:
        return False
    if len(head) < len(expected):
        return False
    if ext == ".webp":
        return head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    return head[: len(expected)] == expected


def save_image(uploaded_file, kind, display_name):
    """Validate (extension + magic bytes) and store a website image.

    Returns the relative path under ``photos/<kind>/``. Raises ValueError
    with a user-facing message on any rejection.
    """
    if kind not in ("website", "gallery", "branding", "news"):
        raise ValueError("Invalid upload folder.")
    filename = getattr(uploaded_file, "name", "") or ""
    ext = Path(filename).suffix.lower()
    if ext not in WEBSITE_IMAGE_EXTENSIONS:
        raise ValueError("Image must be JPG, PNG or WEBP.")
    if getattr(uploaded_file, "size", 0) and uploaded_file.size > MAX_IMAGE_BYTES:
        raise ValueError("Image must be under 3MB.")
    uploaded_file.seek(0)
    head = uploaded_file.read(12)
    uploaded_file.seek(0)
    if not _magic_ok(head, ext):
        raise ValueError("This file is not a valid image.")
    stamp = timezone.now().strftime("%Y%m%d-%H%M%S")
    token = uuid.uuid4().hex[:8]
    new_name = f"{slugify_name(display_name)}_{stamp}_{token}{ext}"
    rel_path = f"photos/{kind}/{new_name}"
    if object_storage.is_enabled():
        uploaded_file.seek(0)
        object_storage.save(rel_path, uploaded_file.read(), content_type_for(ext))
        return rel_path
    folder = Path(settings.MEDIA_ROOT) / "photos" / kind
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / new_name
    with dest.open("wb+") as out:
        for chunk in uploaded_file.chunks():
            out.write(chunk)
    return rel_path


def save_brochure(uploaded_file, display_name):
    """Store the admission brochure (PDF only, 10MB cap) under files/website/."""
    filename = getattr(uploaded_file, "name", "") or ""
    ext = Path(filename).suffix.lower()
    if ext != ".pdf":
        raise ValueError("Brochure must be a PDF.")
    if getattr(uploaded_file, "size", 0) and uploaded_file.size > MAX_BROCHURE_BYTES:
        raise ValueError("PDF must be under 10MB.")
    uploaded_file.seek(0)
    head = uploaded_file.read(5)
    uploaded_file.seek(0)
    if head[:5] != b"%PDF-":
        raise ValueError("This file is not a valid PDF.")
    stamp = timezone.now().strftime("%Y%m%d-%H%M%S")
    token = uuid.uuid4().hex[:8]
    new_name = f"{slugify_name(display_name)}_{stamp}_{token}.pdf"
    rel_path = f"files/website/{new_name}"
    if object_storage.is_enabled():
        uploaded_file.seek(0)
        object_storage.save(rel_path, uploaded_file.read(), content_type_for(".pdf"))
        return rel_path
    folder = Path(settings.MEDIA_ROOT) / "files" / "website"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / new_name
    with dest.open("wb+") as out:
        for chunk in uploaded_file.chunks():
            out.write(chunk)
    return rel_path
