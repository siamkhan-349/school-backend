"""Explain (and check) why uploads answer 500 on a deployed server.

Teacher documents / photos, student photos and website images all end up in
``MEDIA_ROOT`` when ``MEDIA_STORAGE`` is off. If the app process cannot create
files there, every upload answers a bare 500 while the rest of the API keeps
working — exactly the confusing "PDF/document add hocche na" report.

    python manage.py media_doctor

Run it on the server **as the account Gunicorn runs as**, otherwise the write
test proves nothing:

    sudo -u www-data python manage.py media_doctor

Exit code is 1 when a write test fails, so a deploy script can gate on it.
"""

import getpass
import os
import shutil
import stat
import sys
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from core import object_storage
from core.photos import photo_url, public_media_origin

# The folders the upload views create on first write (see core.photos and
# website.uploads). Checking the leaf folders too catches a media/ tree whose
# parent is writable but whose subfolders were deployed root-owned.
CHECK_DIRS = (
    "",
    "photos",
    "photos/teachers",
    "documents",
    "documents/teachers",
)


def _who():
    uid = os.getuid() if hasattr(os, "getuid") else "?"
    gid = os.getgid() if hasattr(os, "getgid") else "?"
    return f"{getpass.getuser()} (uid={uid} gid={gid})"


def _mode(path):
    try:
        return stat.filemode(path.stat().st_mode)
    except OSError:
        return "??????????"


def _probe(folder):
    """Try a real create/remove in ``folder``. Returns (ok, detail)."""
    probe = folder / ".media_doctor_probe"
    try:
        with probe.open("wb") as handle:
            handle.write(b"probe")
        probe.unlink()
        return True, "write test passed"
    except OSError as exc:
        return False, f"{type(exc).__name__}: {exc.strerror or exc}"


class Command(BaseCommand):
    help = "Show which upload pipeline is active and whether MEDIA_ROOT is writable."

    def handle(self, *args, **options):
        media_root = Path(settings.MEDIA_ROOT)
        storage_on = object_storage.is_enabled()
        failures = []

        self.stdout.write(self.style.MIGRATE_HEADING("Settings"))
        self.stdout.write(f"  DJANGO_DEBUG        : {settings.DEBUG}")
        self.stdout.write(f"  MEDIA_URL           : {settings.MEDIA_URL!r}")
        self.stdout.write(f"  MEDIA_ROOT          : {media_root}")
        self.stdout.write(f"  MEDIA_STORAGE flag  : {object_storage._flag_on()}")
        self.stdout.write(f"  object storage on   : {storage_on}")
        self.stdout.write(f"  MEDIA_PUBLIC_BASE   : {public_media_origin()!r}")
        self.stdout.write(f"  sample photo_url    : {photo_url('photos/teachers/sample.jpg')!r}")
        self.stdout.write(f"  process user        : {_who()}")

        if storage_on:
            self.stdout.write(
                self.style.SUCCESS(
                    "\nObject storage is ON — new uploads go to the bucket, not "
                    "MEDIA_ROOT. A 500 here means boto3 is missing or the AWS_* "
                    "credentials are wrong (check the server log for "
                    "ModuleNotFoundError / ClientError)."
                )
            )
            if not object_storage.has_public_url():
                self.stdout.write(
                    self.style.WARNING(
                        "  AWS_ENDPOINT_URL_S3 is missing — uploads would still "
                        "write, but photo_url() falls back to /media/ links."
                    )
                )
            return

        self.stdout.write(
            "\nObject storage is OFF — uploads are written to MEDIA_ROOT on this "
            "machine. Checking it now."
        )

        for rel in CHECK_DIRS:
            folder = media_root / rel if rel else media_root
            label = f"media/{rel}" if rel else "media/"
            if not folder.exists():
                # The upload views create the leaf folder on first write
                # (parents=True); missing is only a problem when creation
                # itself is refused.
                try:
                    folder.mkdir(parents=True)
                    self.stdout.write(self.style.SUCCESS(f"  {label:<24} created"))
                except OSError as exc:
                    failures.append(
                        f"{label}: cannot create ({exc.strerror or exc})"
                    )
                    self.stdout.write(
                        self.style.ERROR(f"  {label:<24} MISSING, cannot create")
                    )
                    continue
            writable = os.access(folder, os.W_OK)
            ok, detail = _probe(folder) if writable else (False, "directory not writable")
            if not ok:
                failures.append(f"{label}: {detail}")
            style = self.style.SUCCESS if ok else self.style.ERROR
            self.stdout.write(
                style(f"  {label:<24} {_mode(folder)}  {detail}")
            )

        try:
            usage = shutil.disk_usage(media_root)
            free_mb = usage.free / (1024 * 1024)
            self.stdout.write(f"\n  free disk on MEDIA_ROOT: {free_mb:.0f} MB")
            if free_mb < 200:
                failures.append(f"only {free_mb:.0f} MB free on MEDIA_ROOT")
        except OSError as exc:
            self.stdout.write(f"\n  free disk: unknown ({exc})")

        if failures:
            self.stderr.write(self.style.ERROR("\nUploads will return 500:"))
            for item in failures:
                self.stderr.write(f"  - {item}")
            self.stderr.write(
                "\nFix (as root, using the user printed above and the real path):\n"
                "  chown -R <app-user>:<app-user> <MEDIA_ROOT>\n"
                "  chmod -R u+rwX,g+rwX <MEDIA_ROOT>\n"
                "  # after every git pull / rsync deploy, because checkouts come\n"
                "  # back root-owned — keep this line in the deploy script.\n"
                "\n  # If the service sandbox is the cause, allow the folder:\n"
                "  systemctl edit <gunicorn-service>   # ReadWritePaths=<MEDIA_ROOT>\n"
                "\n  # SELinux hosts also need:\n"
                "  chcon -Rt httpd_sys_rw_content_t <MEDIA_ROOT>"
            )
            sys.exit(1)

        self.stdout.write(self.style.SUCCESS("\nMEDIA_ROOT is writable — uploads should work."))
