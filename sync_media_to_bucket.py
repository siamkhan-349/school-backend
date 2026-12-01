"""One-off sync: upload the local MEDIA_ROOT tree into the Neon bucket.

Every stored name is immutable (slug + timestamp + token), so a plain
upload-if-missing pass is a complete sync: objects already in the bucket are
skipped, local-only files land under the same relative key the DB rows use.
"""
import os
import sys
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

CONTENT_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".pdf": "application/pdf",
}

ENDPOINT = "https://br-young-salad-a1ywfk92.storage.c-1.ap-southeast-1.aws.neon.tech"
BUCKET = "media"
ROOT = Path(__file__).resolve().parent / "media"

client = boto3.client(
    "s3",
    endpoint_url=ENDPOINT,
    region_name="ap-southeast-1",
    aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
    aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
    config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
)

uploaded, skipped = [], []
for path in sorted(ROOT.rglob("*")):
    if not path.is_file():
        continue
    key = path.relative_to(ROOT).as_posix()
    try:
        client.head_object(Bucket=BUCKET, Key=key)
        skipped.append(key)
        continue
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in {"404", "NoSuchKey", "NotFound"}:
            raise
    client.put_object(
        Bucket=BUCKET,
        Key=key,
        Body=path.read_bytes(),
        ContentType=CONTENT_TYPES.get(path.suffix.lower(), "application/octet-stream"),
        CacheControl="public, max-age=31536000, immutable",
    )
    uploaded.append(key)

print(f"uploaded: {len(uploaded)}  skipped(existing): {len(skipped)}")
for key in uploaded:
    print(f"  + {key}")
