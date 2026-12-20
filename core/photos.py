"""Shared photo upload for students / teachers / website media.

Where a file lands, decided by the environment:

- **Storage on** (strictly opt-in: ``MEDIA_STORAGE=1`` plus the AWS_* bucket
  credentials — Neon Object Storage, see ``core.object_storage``): the
  validated bytes go to the ``media``
  bucket under ``photos/<kind>/`` and ``photo_url()`` maps the relative
  path to the bucket's public URL. Files survive redeploys because no
  app-server disk is involved.
- **Storage off** (fresh clone, laptop dev): files land under
  ``MEDIA_ROOT/photos/<kind>/`` as before and Django serves them at
  ``/media/...`` (see ``config/urls.py``) — locally through the Vite
  proxy, in production straight from the backend origin.

Either way the DB keeps the same relative path (``photos/students/...``),
so switching storage on never rewires the models.
"""

import os
import re
import uuid
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from core import object_storage

ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
MAX_BYTES = 5 * 1024 * 1024
PHOTO_KINDS = ("students", "teachers", "website", "gallery", "branding", "applications")
ALLOWED_DOCUMENT_EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png", ".doc", ".docx"}
MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
DOCUMENT_KINDS = ("teachers", "students", "applications")
_CONTENT_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".pdf": "application/pdf",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


def content_type_for(ext):
    """MIME type for a validated extension ('' falls back to octet-stream)."""
    return _CONTENT_TYPES.get(str(ext or "").lower(), "application/octet-stream")


def public_media_origin():
    """Absolute origin that hosts ``/media/`` — always the app API in prod."""
    return os.environ.get("MEDIA_PUBLIC_BASE", "").strip().rstrip("/")


def slugify_name(name):
    """Filesystem-safe stem that keeps unicode letters (Bengali names stay readable)."""
    stem = re.sub(r"[^\w]+", "-", str(name or "").strip().lower(), flags=re.UNICODE)
    stem = stem.strip("-")[:50] or "photo"
    return stem


def store_upload(uploaded_file, rel_path, dest_folder, filename, ext):
    """Put validated bytes in the active store (bucket or MEDIA_ROOT).

    Raises ``StorageUnavailable`` when the *server* cannot write, so the API
    answers 503 with an actionable message instead of an HTML 500.
    """
    if object_storage.is_enabled():
        try:
            uploaded_file.seek(0)
            object_storage.save(rel_path, uploaded_file.read(), content_type_for(ext))
        except Exception as exc:  # boto3 missing, bad creds, network, permission
            raise object_storage.StorageUnavailable(
                "The server could not save this file — object storage is "
                "unavailable. Ask the administrator to check the AWS_* settings."
            ) from exc
        return
    try:
        dest_folder.mkdir(parents=True, exist_ok=True)
        with (dest_folder / filename).open("wb+") as out:
            for chunk in uploaded_file.chunks():
                out.write(chunk)
    except OSError as exc:
        raise object_storage.StorageUnavailable(
            "The server could not save this file — its media folder is not "
            "writable. Ask the administrator to run `python manage.py media_doctor`."
        ) from exc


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
    rel_path = f"photos/{kind}/{new_name}"
    folder = Path(settings.MEDIA_ROOT) / "photos" / kind
    store_upload(uploaded_file, rel_path, folder, new_name, ext)
    return rel_path


def save_document(uploaded_file, kind, display_name):
    """Validate, rename and store an uploaded document. Returns the path."""
    if kind not in DOCUMENT_KINDS:
        raise ValueError("Invalid document folder.")
    filename = getattr(uploaded_file, "name", "") or ""
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_DOCUMENT_EXTENSIONS:
        raise ValueError("Document must be PDF, DOC, DOCX, JPG or PNG.")
    if getattr(uploaded_file, "size", 0) and uploaded_file.size > MAX_DOCUMENT_BYTES:
        raise ValueError("Document must be under 10MB.")
    stamp = timezone.now().strftime("%Y%m%d-%H%M%S")
    token = uuid.uuid4().hex[:8]
    new_name = f"{slugify_name(display_name)}_{stamp}_{token}{ext}"
    rel_path = f"documents/{kind}/{new_name}"
    folder = Path(settings.MEDIA_ROOT) / "documents" / kind
    store_upload(uploaded_file, rel_path, folder, new_name, ext)
    return rel_path


def photo_url(rel_path):
    """Public URL for a stored relative path ('' = none).

    Already-absolute values pass through untouched. With object storage the
    relative path becomes the bucket's public URL; otherwise it stays a
    ``/media/`` URL, made absolute when MEDIA_PUBLIC_BASE is set (production)
    and left origin-relative when not (local dev — Vite proxies it).
    """
    rel = str(rel_path or "").strip().lstrip("/")
    if not rel:
        return ""
    if rel.startswith(("http://", "https://")):
        return rel
    if object_storage.has_public_url() or object_storage.is_enabled():
        return object_storage.public_url(rel)
    base = str(getattr(settings, "MEDIA_URL", "media/")).strip("/") or "media"
    url = f"/{base}/{rel}"
    origin = public_media_origin()
    return f"{origin}{url}" if origin else url


def delete_photo(rel_path):
    """Remove a previously stored photo file, if it still exists."""
    rel = str(rel_path or "").strip().lstrip("/")
    if not rel or ".." in Path(rel).parts:
        return
    if object_storage.is_enabled():
        object_storage.delete(rel)
        return
    try:
        target = Path(settings.MEDIA_ROOT) / rel
        if target.is_file():
            target.unlink()
    except OSError:
        pass
