"""S3-compatible object storage for uploaded media (Neon Object Storage) —
STRICTLY OPT-IN.

Storage never turns on implicitly. It activates only when BOTH are true:

- the explicit ``MEDIA_STORAGE`` flag is set ("1"/"true"/"yes"/"on"), and
- the bucket credentials exist (Neon injects them as standard AWS env vars:
  ``AWS_ACCESS_KEY_ID``, ``AWS_SECRET_ACCESS_KEY``, ``AWS_ENDPOINT_URL_S3``,
  ``AWS_REGION``)

When it IS on: uploads land in the ``media`` bucket (a ``public_read``
bucket — anonymous GET, authenticated writes) and ``core.photos.photo_url()``
maps the stored relative path to the object's public URL. The database keeps
storing the same relative path (``photos/students/...``) either way — only
where the bytes live differs. Files survive redeploys because nothing sits
on the app server's ephemeral disk.

When it is OFF — the default, i.e. every laptop and fresh clone — callers
fall back to the classic ``MEDIA_ROOT`` disk pipeline: files in the backend
``media`` folder, path in the DB, served at ``/media/``. Zero setup.
"""

import os
from typing import Any


class StorageUnavailable(RuntimeError):
    """An upload could not be written to its media store (disk or bucket).

    Validation problems stay ``ValueError`` (a 400 with the user's mistake in
    the message); this one means the *server* cannot store a valid file. The
    DRF exception handler turns it into a 503 envelope so the admin sees
    "media storage is unavailable" instead of a blank "Server Error (500)".
    """


# Explicit opt-in gate: without this flag storage stays off no matter which
# credentials are floating around in the environment.
_ENABLED_ENV = "MEDIA_STORAGE"

# Credential env vars required alongside the flag (Neon injects these names).
_REQUIRED_ENV = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_ENDPOINT_URL_S3")


def _flag_on() -> bool:
    raw = (os.environ.get(_ENABLED_ENV) or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def bucket_name() -> str:
    return os.environ.get("MEDIA_BUCKET", "media")


def is_enabled() -> bool:
    """True only with the explicit flag AND every required credential present."""
    return _flag_on() and bool(all(os.environ.get(key, "").strip() for key in _REQUIRED_ENV))


def has_public_url() -> bool:
    """True if storage is flagged on and public endpoint is configured."""
    return _flag_on() and bool((os.environ.get("AWS_ENDPOINT_URL_S3") or "").strip())


def _client() -> Any:
    # boto3 is imported lazily so a machine without the dependency can still
    # run the disabled/disk code path (is_enabled() guards every call site).
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        endpoint_url=os.environ["AWS_ENDPOINT_URL_S3"].strip(),
        region_name=(os.environ.get("AWS_REGION") or "").strip() or "us-east-1",
        aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"].strip(),
        aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"].strip(),
        # Neon buckets are addressed path-style (endpoint/bucket/key), never
        # virtual-host style, and accept SigV4 signatures only.
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )


def public_url(rel_path: str) -> str:
    """Stable public read URL for an object key.

    Upload names are immutable (timestamp + token), so the URL is safe to
    cache at the edge for as long as the object exists.
    """
    endpoint = (os.environ.get("AWS_ENDPOINT_URL_S3") or "").strip().rstrip("/")
    if not endpoint or not rel_path:
        return ""
    return f"{endpoint}/{bucket_name()}/{rel_path}"


def save(rel_path: str, data: bytes, content_type: str) -> None:
    _client().put_object(
        Bucket=bucket_name(),
        Key=rel_path,
        Body=data,
        ContentType=content_type,
        # Every upload is renamed with a timestamp + token before it lands,
        # so an object's bytes can never change under its key — cache hard.
        CacheControl="public, max-age=31536000, immutable",
    )


def delete(rel_path: str) -> None:
    from botocore.exceptions import ClientError

    try:
        _client().delete_object(Bucket=bucket_name(), Key=rel_path)
    except ClientError:
        # Deleting is best-effort; a failed delete must not fail the request
        # that merely asked to remove a photo/paper.
        pass
