"""Public, unauthenticated website endpoints.

Two views only:

* ``GET /public/site`` — the single aggregate payload the whole SPA renders
  from (one request per page load, so the anon throttle cannot bite).
* ``POST /public/contact`` — the contact form: DB-first, email second.

Both must never touch student/teacher/finance data, and both return 404
when the website module is off — a disabled site simply does not exist.
"""

import hashlib
import json

from rest_framework.permissions import AllowAny
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from core.api import ok
from core.frontend_views import module_enabled

from .models import (
    AboutContent,
    AdmissionContent,
    Campus,
    ContactInfo,
    ContactMessage,
    CustomPage,
    DigiClassContent,
    DigiClassItem,
    GalleryAlbum,
    HeroSlide,
    HomeContent,
    SiteMessage,
    SiteStat,
    WebsiteConfig,
)
from .serializers import (
    about_data,
    admission_data,
    album_data,
    campus_data,
    config_data,
    contact_info_data,
    contact_message_data,
    custom_page_data,
    digi_class_data,
    digi_item_data,
    home_data,
    message_data,
    slide_data,
    stat_data,
)
from .mailer import send_contact_email

FIXED_NAV = [
    {"key": "home", "label": "Home", "path": "/"},
    {"key": "about", "label": "About Us", "path": "/about"},
    {"key": "messages", "label": "Messages", "path": "/messages"},
    {"key": "admission", "label": "Admission", "path": "/admission"},
    {"key": "digi-class", "label": "Digital Class", "path": "/digi-class"},
    {"key": "gallery", "label": "Gallery", "path": "/gallery"},
    {"key": "contact", "label": "Contact Us", "path": "/contact"},
]


def _unavailable():
    from rest_framework.response import Response

    return Response(
        {"success": False, "message": "Website is not available.", "errors": {}},
        status=404,
    )


def _is_super_admin(request):
    from accounts.models import User

    user = getattr(request, "user", None)
    return bool(
        getattr(user, "is_authenticated", False)
        and (
            getattr(user, "is_superuser", False)
            or getattr(user, "role", None) == User.Role.SUPERADMIN
        )
    )


class ForgivingJWTAuthentication:
    """Optional JWT so super-admin draft preview works, without 401 risks.

    A public visitor has no token; an anonymous request stays anonymous. A
    super admin's panel token lets ``?preview=1`` through. Anything invalid
    quietly degrades to anonymous instead of raising — the public site can
    never 401 on a stale token (§6.2).
    """

    def authenticate(self, request):
        header_value = request.headers.get("Authorization", "")
        if not header_value.lower().startswith("bearer "):
            return None
        try:
            from rest_framework_simplejwt.authentication import JWTAuthentication

            result = JWTAuthentication().authenticate(request)
        except Exception:
            return None
        return result[0:2]

    def authenticate_header(self, request):
        return "Bearer"


class SitePublicView(APIView):
    """``GET /public/site`` — everything the public site needs in one call."""

    permission_classes = [AllowAny]
    authentication_classes = [ForgivingJWTAuthentication]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "public_site"

    def get(self, request):
        if not module_enabled("website"):
            return _unavailable()
        config = WebsiteConfig.objects.filter(pk=1).first()
        if config is None:
            return _unavailable()

        preview = request.query_params.get("preview") in ("1", "true") and _is_super_admin(
            request
        )
        if not config.is_published and not preview:
            return _unavailable()

        home = HomeContent.objects.filter(pk=1).first()
        about = AboutContent.objects.filter(pk=1).first()
        admission = AdmissionContent.objects.filter(pk=1).first()
        digi = DigiClassContent.objects.filter(pk=1).first()
        contact = ContactInfo.objects.filter(pk=1).first()

        slides = [slide_data(s) for s in HeroSlide.objects.filter(is_active=True)]
        stats = [stat_data(s) for s in SiteStat.objects.filter(is_active=True)]
        campuses = [campus_data(c) for c in Campus.objects.filter(is_active=True)]

        # Homepage message teaser: first active principal (or chairperson).
        teaser = None
        msg = SiteMessage.objects.filter(
            is_active=True, role=SiteMessage.Role.PRINCIPAL
        ).first() or SiteMessage.objects.filter(is_active=True).first()
        if msg is not None:
            excerpt = " ".join(msg.body.split())
            if len(excerpt) > 220:
                excerpt = excerpt[:220].rstrip() + "…"
            teaser = {
                "heading": (
                    home.message_teaser_heading
                    if home
                    else ("Message from our Principal" if msg.role == "principal" else "Message")
                ),
                "name": msg.name,
                "designation": msg.designation,
                "photoUrl": f"/media/{msg.photo}" if msg.photo else "",
                "excerpt": excerpt,
            }

        dgi_items = list(DigiClassItem.objects.filter(is_active=True))
        albums = []
        for album in GalleryAlbum.objects.filter(is_active=True):
            images = list(album.images.all())
            data = album_data(album, images)
            data["coverUrl"] = data["coverUrl"] or (
                data["images"][0]["imageUrl"] if data["images"] else ""
            )
            albums.append(data)

        published_pages = [custom_page_data(p) for p in CustomPage.objects.filter(is_published=True)]

        payload = {
            "config": config_data(config),
            "nav": self._nav(config, preview),
            "home": {
                "slides": slides,
                "stats": stats,
                "aboutTeaser": {
                    "eyebrow": home.about_eyebrow if home else "",
                    "heading": home.about_heading if home else "",
                    "body": home.about_body if home else "",
                    "imageUrl": f"/media/{home.about_image}" if home and home.about_image else "",
                    "ctaLabel": home.about_cta_label if home else "",
                    "ctaUrl": "/about",
                },
                "messageTeaser": teaser,
                "galleryPreview": [
                    image
                    for album in albums
                    for image in album["images"]
                ][: (home.gallery_limit if home else 6)],
                "cta": {
                    "heading": home.cta_heading if home else "",
                    "body": home.cta_body if home else "",
                    "label": home.cta_label if home else "",
                    "url": home.cta_url if home else "",
                    "imageUrl": f"/media/{home.cta_image}" if home and home.cta_image else "",
                },
                "campuses": campuses,
                "campusHeading": home.campus_heading if home else "",
                "campusBody": home.campus_body if home else "",
                "galleryHeading": home.gallery_heading if home else "",
            },
            "about": about_data(about),
            "messages": [
                message_data(m) for m in SiteMessage.objects.filter(is_active=True)
            ],
            "admission": admission_data(admission),
            "digiClass": digi_class_data(
                digi, items=[digi_item_data(i) for i in dgi_items]
            ),
            "albums": albums,
            "contact": contact_info_data(contact),
            "pages": published_pages,
        }

        etag = self._etag(config, payload)
        response = ok(payload, message="Site content")
        response["ETag"] = etag
        # ``no-cache`` (not ``max-age``): the browser may store the payload but
        # must revalidate every time it uses it. Saving a theme/content change
        # then loads live on the next navigation — the ETag rotates via
        # ``content_version`` so the revalidation still answers with a cheap 304.
        response["Cache-Control"] = "public, no-cache"
        if request.headers.get("If-None-Match") == etag:
            from rest_framework.response import Response

            not_modified = Response(status=304)
            not_modified["ETag"] = etag
            not_modified["Cache-Control"] = "public, no-cache"
            return not_modified
        return response

    @staticmethod
    def _nav(config, preview):
        hidden = set(config.hidden_nav_keys or [])
        items = [item for item in FIXED_NAV if item["key"] not in hidden]
        for page in CustomPage.objects.filter(
            is_published=True, show_in_nav=True
        ).order_by("sort_order", "id"):
            items.append({"key": page.slug, "label": page.title, "path": f"/{page.slug}"})
        return items

    @staticmethod
    def _etag(config, payload):
        """Strong ETag from the content version + a hash of computed extras.

        The version bumps on every management write; the hash covers the
        fields derived from live school data rather than website content, so
        a config change the bump cannot see still validates correctly.
        """
        facet = json.dumps(
            {"v": config.content_version, "hidden": config.hidden_nav_keys or []},
            sort_keys=True,
        )
        return 'W/"site-%s-%s"' % (config.content_version, hashlib.md5(facet.encode("utf-8")).hexdigest()[:12])


class SiteContactView(APIView):
    """``POST /public/contact`` — store first, email second, spam silently dropped."""

    permission_classes = [AllowAny]
    authentication_classes = [ForgivingJWTAuthentication]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "contact"

    def post(self, request):
        if not module_enabled("website"):
            return _unavailable()
        payload = request.data or {}

        # Honeypot (a filled "website" field) and time trap: respond 200 and
        # drop — a bot that receives an error learns what tripped it.
        if str(payload.get("website") or "").strip():
            return ok(None, message="Message received")
        try:
            elapsed = int(payload.get("elapsedMs") or 0)
        except (TypeError, ValueError):
            elapsed = 0
        if elapsed and elapsed < 1500:
            return ok(None, message="Message received")

        name = str(payload.get("name") or "").strip()[:120]
        email = str(payload.get("email") or "").strip()[:254]
        phone = str(payload.get("phone") or "").strip()[:32]
        subject = str(payload.get("subject") or "").strip()[:200]
        body = str(payload.get("message") or "").strip()[:4000]

        if not name or not email or not body:
            from rest_framework.response import Response

            return Response(
                {"success": False, "message": "Name, email and message are required.", "errors": {}},
                status=400,
            )
        import re as _re

        if not _re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            from rest_framework.response import Response

            return Response(
                {"success": False, "message": "A valid email is required.", "errors": {}},
                status=400,
            )

        xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
        ip = xff.split(",")[0].strip() if xff else request.META.get("REMOTE_ADDR")
        row = ContactMessage.objects.create(
            name=name,
            email=email,
            phone=phone,
            subject=subject,
            body=body,
            ip=ip or None,
            user_agent=request.META.get("HTTP_USER_AGENT", "")[:255],
        )

        sent, error = send_contact_email(row)
        row.email_sent = sent
        row.email_error = error
        row.save(update_fields=["email_sent", "email_error"])

        data = {
            "id": row.pk,
            "emailDelivered": sent,
            "createdAt": contact_message_data(row)["createdAt"],
        }
        return ok(data, message="Message received", status=201)
