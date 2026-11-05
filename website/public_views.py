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

from django.utils import timezone
from rest_framework.permissions import AllowAny
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from core.api import ok
from core.frontend_views import module_enabled
from core.photos import photo_url

from .models import (
    AboutContent,
    AdmissionContent,
    Campus,
    CommitteeMember,
    ContactInfo,
    ContactMessage,
    CustomPage,
    DigiClassContent,
    DigiClassItem,
    DigiClassSection,
    GalleryAlbum,
    HeroSlide,
    HomeContent,
    SiteFaq,
    SiteFeature,
    SiteMessage,
    SiteNewsEvent,
    SiteNotice,
    SiteStat,
    SiteTestimonial,
    Trustee,
    WebsiteConfig,
    WebPageCopy,
)
from .serializers import (
    about_data,
    admission_data,
    admission_spotlight_data,
    album_data,
    campus_data,
    committee_member_data,
    config_data,
    contact_info_data,
    contact_message_data,
    custom_page_data,
    digi_class_data,
    digi_item_data,
    digi_section_data,
    faq_data,
    feature_data,
    home_data,
    home_map_data,
    home_section_order,
    home_sections,
    message_data,
    page_copy_data,
    site_news_event_data,
    notice_data,
    slide_data,
    stat_data,
    testimonial_data,
    trustee_detail_data,
    trustee_summary_data,
)
from .mailer import send_contact_email

FIXED_NAV = [
    {"key": "home", "label": "Home", "path": "/"},
    {"key": "about", "label": "About Us", "path": "/about"},
    {"key": "committee", "label": "Managing Committee", "path": "/managing-committee"},
    {"key": "trustees", "label": "Board of Trustees", "path": "/board-of-trustees"},
    {"key": "messages", "label": "Messages", "path": "/messages"},
    {"key": "admission", "label": "Admission", "path": "/admission"},
    {"key": "notices", "label": "Notices", "path": "/notices"},
    {"key": "digital-class", "label": "Digital Class", "path": "/digital-class"},
    {"key": "gallery", "label": "Gallery", "path": "/gallery"},
    {"key": "contact", "label": "Contact Us", "path": "/contact"},
]

# The nav is one level deep: a child sits inside a parent's dropdown, a
# parent may not itself be nested. Children keep their own label/path.
FIXED_NAV_KEYS = frozenset(item["key"] for item in FIXED_NAV)


def nav_parent(nesting, key, key_set):
    """Return the valid parent key for ``key``, or ``None``.

    Guards against hand-edited/stale JSON: the parent must be a known key,
    must not be the item itself, and must not be a child elsewhere (one
    level only). Cycles are impossible because a child can never be a parent.
    """
    parent = (nesting or {}).get(key)
    if not parent or parent == key:
        return None
    if parent not in key_set:
        return None
    if (nesting or {}).get(parent):
        return None
    return parent


def nest_nav(items, hidden, nesting):
    """Attach ``children`` to parents and drop nested items from the top level.

    ``items`` is the flat, already-ordered, already-hidden-filtered list. A
    child whose parent is hidden or missing falls back to the top level, so
    nesting can never make a page unreachable.
    """
    key_set = {item["key"] for item in items}
    by_key = {item["key"]: item for item in items}
    parents = {}
    for item in items:
        parent = nav_parent(nesting, item["key"], key_set)
        if parent is None:
            continue
        if parent in hidden:
            continue
        parents[item["key"]] = parent
    roots = []
    for item in items:
        key = item["key"]
        parent = parents.get(key)
        if parent is None:
            roots.append(item)
            continue
        children = by_key[parent].setdefault("children", [])
        children.append(item)
    for item in roots:
        # Empty lists confuse the client; prune when nothing is nested.
        if item.get("children") == []:
            item.pop("children", None)
    return roots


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
        notices = [notice_data(n) for n in SiteNotice.objects.filter(is_active=True)]
        # The /notices board is fed exclusively by the Website → News & Events
        # tab. Rows the super admin has not published yet stay hidden unless a
        # super admin is previewing the draft.
        board_news = SiteNewsEvent.objects.order_by("-event_date", "-id")
        if not preview:
            board_news = board_news.filter(is_published=True)
        board_notices = [site_news_event_data(row) for row in board_news]
        board_limit = max(1, min((home.notice_board_limit if home else 5) or 5, 12))
        today = timezone.localdate()
        latest_notices = sorted(
            (
                row
                for row in board_notices
                if row["kind"] not in ("event", "meeting")
            ),
            key=lambda row: (row["publishedOn"], row["id"]),
            reverse=True,
        )[:board_limit]
        upcoming_events = sorted(
            (
                row
                for row in board_notices
                if row["kind"] in ("event", "meeting") and row["eventDate"] >= today.isoformat()
            ),
            key=lambda row: row["eventDate"],
        )[:board_limit]
        features = [
            feature_data(f) for f in SiteFeature.objects.filter(is_active=True)
        ]
        testimonials = [
            testimonial_data(t)
            for t in SiteTestimonial.objects.filter(is_active=True)
        ]
        faqs = [faq_data(f) for f in SiteFaq.objects.filter(is_active=True)]

        # Homepage message teaser: the role pinned in Home Content, else the
        # first active principal, else the first active message of any role.
        teaser = None
        wanted_role = home.message_teaser_role if home else ""
        msg = None
        if wanted_role:
            msg = SiteMessage.objects.filter(is_active=True, role=wanted_role).first()
        if msg is None:
            msg = SiteMessage.objects.filter(
                is_active=True, role=SiteMessage.Role.PRINCIPAL
            ).first() or SiteMessage.objects.filter(is_active=True).first()
        if msg is not None:
            excerpt = " ".join(msg.body.split())
            if len(excerpt) > 220:
                excerpt = excerpt[:220].rstrip() + "…"
            label = msg.designation or msg.role.replace("-", " ").title()
            fallback_heading = f"Message from our {label}"
            teaser = {
                "heading": (home.message_teaser_heading if home else "") or fallback_heading,
                "name": msg.name,
                "designation": msg.designation,
                "photoUrl": photo_url(msg.photo),
                "excerpt": excerpt,
                "ctaLabel": (home.message_teaser_cta_label if home else "") or "Read full message",
                "ctaUrl": (home.message_teaser_cta_url if home else "") or "/messages",
            }

        dgi_items = list(DigiClassItem.objects.filter(is_active=True))
        digi_sections = list(DigiClassSection.objects.filter(is_active=True))
        albums = []
        for album in GalleryAlbum.objects.filter(is_active=True):
            images = list(album.images.all())
            data = album_data(album, images)
            data["coverUrl"] = data["coverUrl"] or (
                data["images"][0]["imageUrl"] if data["images"] else ""
            )
            albums.append(data)

        published_pages = [custom_page_data(p) for p in CustomPage.objects.filter(is_published=True)]

        config_payload = config_data(config)
        # Raw storage paths are management-only; the public payload only needs
        # the ready-to-use URLs above.
        for path_key in ("logoPath", "logoFullPath", "faviconPath", "ogImagePath"):
            config_payload.pop(path_key, None)

        payload = {
            "config": config_payload,
            "nav": self._nav(config, preview),
            "pageCopy": page_copy_data(
                WebPageCopy.objects.filter(pk=1).first() or WebPageCopy(pk=1)
            ),
            "notices": notices,
            "home": {
                "heroMode": (home.hero_mode or "slider") if home else "slider",
                "heroInterval": (home.hero_interval if home else 6) or 6,
                "slides": slides,
                "stats": stats,
                "statsHeading": home.stats_heading if home else "",
                "statsBody": home.stats_body if home else "",
                "aboutTeaser": {
                    "eyebrow": home.about_eyebrow if home else "",
                    "heading": home.about_heading if home else "",
                    "body": home.about_body if home else "",
                    "imageUrl": photo_url(home.about_image) if home else "",
                    "ctaLabel": home.about_cta_label if home else "",
                    "ctaUrl": (home.about_cta_url if home else "") or "/about",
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
                    "imageUrl": photo_url(home.cta_image) if home else "",
                },
                "campuses": campuses,
                "campusHeading": home.campus_heading if home else "",
                "campusBody": home.campus_body if home else "",
                "galleryHeading": home.gallery_heading if home else "",
                "map": home_map_data(home),
                "admissionSpotlight": admission_spotlight_data(admission, home),
                "noticeBoard": {
                    "heading": home.notice_board_heading if home else "",
                    "body": home.notice_board_body if home else "",
                    "limit": board_limit,
                    "notices": latest_notices,
                    "events": upcoming_events,
                },
                "features": {
                    "heading": home.features_heading if home else "",
                    "body": home.features_body if home else "",
                    "items": features,
                },
                "testimonials": {
                    "heading": home.testimonials_heading if home else "",
                    "body": home.testimonials_body if home else "",
                    "items": testimonials,
                },
                "faq": {
                    "heading": home.faq_heading if home else "",
                    "body": home.faq_body if home else "",
                    "items": faqs,
                },
                "sections": home_sections(home),
                "sectionOrder": home_section_order(home),
            },
            "boardNotices": board_notices,
            # Drives the site's "Apply for Admission" CTA (header + admission
            # page): ON → internal /apply; OFF → today's external link. Its
            # own facet in the ETag so a module toggle revalidates caches.
            "applyEnabled": module_enabled("online_apply"),
            "about": about_data(about),
            "committee": [
                committee_member_data(m)
                for m in CommitteeMember.objects.filter(is_active=True)
            ],
            # List fields only — biography/message load from
            # /public/trustees/<slug> when a profile is opened.
            "trustees": [
                trustee_summary_data(t)
                for t in Trustee.objects.filter(is_active=True)
            ],
            "messages": [
                message_data(m) for m in SiteMessage.objects.filter(is_active=True)
            ],
            "admission": admission_data(admission),
            "digiClass": digi_class_data(
                digi,
                items=[digi_item_data(i) for i in dgi_items],
                sections=[digi_section_data(s) for s in digi_sections],
            ),
            "albums": albums,
            "contact": contact_info_data(contact),
            "pages": published_pages,
        }

        etag = self._etag(
            config, board_notices, module_enabled("online_apply")
        )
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
        # The page used to be /digi-class; keep hiding it for configs saved
        # before the rename.
        if "digi-class" in hidden:
            hidden.add("digital-class")
        items = [dict(item) for item in FIXED_NAV if item["key"] not in hidden]
        for page in CustomPage.objects.filter(
            is_published=True, show_in_nav=True
        ).order_by("sort_order", "id"):
            items.append({"key": page.slug, "label": page.title, "path": f"/{page.slug}"})
        return nest_nav(items, hidden, config.nav_nesting or {})

    @staticmethod
    def _etag(config, board_notices, apply_enabled=False):
        """Strong ETag from the content version + a hash of computed extras.

        The version bumps on every management write — including the Website →
        News & Events tab, which feeds the board — so the hash is a belt-and-
        braces guard for anything the version could miss. Without it a browser
        revalidating after a board edit could keep its old 304. The apply
        flag sits here too: enabling/disabling the Online Apply module swaps
        the site's CTA target, and that swap must rotate the 304s.
        """
        facet = json.dumps(
            {
                "v": config.content_version,
                "hidden": config.hidden_nav_keys or [],
                "nesting": config.nav_nesting or {},
                "board": board_notices,
                "apply": bool(apply_enabled),
            },
            sort_keys=True,
            default=str,
        )
        return 'W/"site-%s-%s"' % (config.content_version, hashlib.md5(facet.encode("utf-8")).hexdigest()[:12])


class SitePublicEventView(APIView):
    """``GET /public/events`` — the public board rows on their own.

    The aggregate ``/public/site`` payload already embeds the same rows; this
    endpoint exists for clients that only need the board (filters: ``type``,
    ``upcoming=1``, ``limit``). The rows are the Website → News & Events items
    — the school-management module never surfaces here.
    """

    permission_classes = [AllowAny]
    authentication_classes = [ForgivingJWTAuthentication]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "public_site"

    def get(self, request):
        if not module_enabled("website"):
            return _unavailable()
        config = WebsiteConfig.objects.filter(pk=1).first()
        if config is None or not config.is_published:
            return _unavailable()

        rows = SiteNewsEvent.objects.filter(is_published=True)
        kind = str(request.query_params.get("type") or "").strip()
        if kind:
            if kind not in SiteNewsEvent.Kind.values:
                from rest_framework.response import Response

                return Response(
                    {"success": False, "message": "Unknown event type.", "errors": {}},
                    status=400,
                )
            rows = rows.filter(type=kind)
        if request.query_params.get("upcoming") in ("1", "true"):
            rows = rows.filter(event_date__gte=timezone.localdate())

        try:
            limit = int(request.query_params.get("limit") or 100)
        except (TypeError, ValueError):
            limit = 100
        limit = max(1, min(limit, 100))
        return ok(
            [site_news_event_data(row) for row in rows[:limit]],
            message="Public events",
        )


class SitePublicTrusteeView(APIView):
    """``GET /public/trustees/<slug>`` — one trustee with biography + message.

    The aggregate ``/public/site`` payload carries the list fields for the
    Board of Trustees page; the long texts are only needed when a profile is
    opened, so they live here. Same gating as the rest of the public surface:
    module off or site unpublished → 404, inactive → 404 (link rot shows the
    site's own not-found page instead of a half-profile).
    """

    permission_classes = [AllowAny]
    authentication_classes = [ForgivingJWTAuthentication]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "public_site"

    def get(self, request, slug):
        if not module_enabled("website"):
            return _unavailable()
        config = WebsiteConfig.objects.filter(pk=1).first()
        if config is None or not config.is_published:
            return _unavailable()
        trustee = Trustee.objects.filter(slug=slug, is_active=True).first()
        if trustee is None:
            from rest_framework.response import Response

            return Response(
                {"success": False, "message": "Trustee not found.", "errors": {}},
                status=404,
            )
        return ok(trustee_detail_data(trustee), message="Trustee profile")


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
