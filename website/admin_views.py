"""Two-role content management for the public website.

Content endpoints (notices, news/events, gallery, committee, messages, about,
admission, digital-class, campuses, features, testimonials, FAQ, contact inbox,
uploads) allow the platform super admin **and** the institute admin via
``IsWebsiteCmsUser``. Control endpoints (config/theme, home layout, hero
slides, stats, custom pages, SMTP email) stay ``IsSuperAdmin``-only.
Everything sits behind the authentication machinery, unlike the public views.
Writes bump ``WebsiteConfig.content_version`` which drives the public ETag.
"""

from datetime import datetime
from uuid import uuid4

from django.db import models as db_models
from django.shortcuts import get_object_or_404
from django.utils.text import slugify
from rest_framework.response import Response
from rest_framework.status import HTTP_400_BAD_REQUEST, HTTP_404_NOT_FOUND
from rest_framework.views import APIView

from accounts.permissions import IsSuperAdmin, IsWebsiteCmsUser
from core.api import EnvelopeMixin, EnvelopePagination, ok, as_date_iso
from core.photos import photo_url, delete_photo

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
    GalleryImage,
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
    WebsiteEmailSettings,
    WebPageCopy,
)
from .crypto import encrypt, decrypt
from .mailer import send_contact_email, send_test_email
from .maps import resolve_map_embed
from .public_views import FIXED_NAV, FIXED_NAV_KEYS
from .serializers import (
    FOOTER_SECTION_KEYS,
    _clean_list,
    _clean_steps,
    _clean_str,
    about_data,
    admission_data,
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
    email_settings_data,
    page_copy_data,
    faq_data,
    feature_data,
    home_data,
    message_data,
    news_event_admin_data,
    normalise_home_section_order,
    notice_data,
    slide_data,
    stat_data,
    testimonial_data,
    trustee_detail_data,
    trustee_summary_data,
    validate_slug,
)
from .serializers import (
    _sanitise_map_embed,
)
from .uploads import save_brochure, save_image


HOME_SECTION_FLAGS = {
    "hero": "show_hero",
    "admission": "show_admission",
    "stats": "show_stats",
    "about": "show_about",
    "messages": "show_messages",
    "features": "show_features",
    "noticeBoard": "show_notice_board",
    "testimonials": "show_testimonials",
    "campuses": "show_campuses",
    "maps": "show_maps",
    "gallery": "show_gallery",
    "faq": "show_faq",
    "cta": "show_cta",
}


def _clean_bool(value):
    """JSON booleans (plus 0/1 and common strings); "false" must not read True."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _unique_section_key(title):
    """Slug key for a new section; never reused, so items stay attached."""
    base = slugify(title)[:50].strip("-")
    if not base:
        base = f"section-{uuid4().hex[:6]}"
    key = base
    suffix = 2
    while DigiClassSection.objects.filter(key=key).exists():
        key = f"{base}-{suffix}"
        suffix += 1
    return key


def _digi_item_group(value):
    """Item groups are section keys; blank/unknown falls back to the first section."""
    key = str(value or "").strip()
    if key and DigiClassSection.objects.filter(key=key).exists():
        return key
    first = (
        DigiClassSection.objects.order_by("sort_order", "id")
        .values_list("key", flat=True)
        .first()
    )
    return first or "facility"


def _config():
    return WebsiteConfig.objects.filter(pk=1).first() or WebsiteConfig(pk=1)


def bump():
    """Content changed → bump the payload version so ETags rotate."""
    cfg = WebsiteConfig.objects.filter(pk=1).first()
    if cfg:
        cfg.content_version = (cfg.content_version or 0) + 1
        cfg.save(update_fields=["content_version", "updated_at"])


def _safe_int(value, default=0):
    """Best-effort non-negative int for sort orders / limits."""
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


def _as_date(value):
    """DateField value from a YYYY-MM-DD payload; None when blank/invalid."""

    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        return None


def _next_sort_order(model):
    """Append new rows instead of letting them jump to the top."""
    last = model.objects.order_by("-sort_order").values_list("sort_order", flat=True).first()
    return 0 if last is None else last + 1


def _nav_keys():
    """Every key the nav can show: the fixed routes plus custom page slugs.

    Custom pages are now accepted by both path (``hidden_nav_keys``) and
    nesting, so hide/nest works on the pages the admin can actually see in
    nav.
    """
    keys = {item["key"] for item in FIXED_NAV}
    keys.update(CustomPage.objects.values_list("slug", flat=True))
    return keys


def _clean_nav_labels(value):
    """Validate the ``{fixed_key: label}`` rename map from the admin panel.

    Only fixed nav keys accept a custom label (custom pages already carry
    their own title). Empty labels are dropped, which restores the default.
    Bad shapes are rejected outright, same policy as nav nesting.
    """
    if value in (None, ""):
        return {}, None
    if not isinstance(value, dict):
        return {}, "Menu labels must be an object."
    cleaned = {}
    for raw_key, raw_label in value.items():
        key = str(raw_key or "").strip()
        label = _clean_str(raw_label, 64)
        if not key or not label:
            continue
        if key not in FIXED_NAV_KEYS:
            return {}, "Unknown menu item."
        cleaned[key] = label
    return cleaned, None


def _clean_nav_nesting(value, hidden):
    """Validate the ``{child: parent}`` map from the admin panel.

    Returns ``(mapping, error)``. Bad shapes are rejected outright rather than
    dropped silently: a half-saved menu is harder to spot than an error toast.
    """
    if value in (None, ""):
        return {}, None
    if not isinstance(value, dict):
        return {}, "Menu nesting must be an object."
    known = _nav_keys()
    cleaned = {}
    for raw_child, raw_parent in value.items():
        child = str(raw_child or "").strip()
        parent = str(raw_parent or "").strip()
        if not child or not parent:
            continue
        if child not in known or parent not in known:
            return {}, "Unknown menu item."
        if child == parent:
            return {}, "A menu item cannot sit under itself."
        if child in hidden or parent in hidden:
            return {}, "Hidden menu items cannot be nested."
        if child in cleaned.values():
            return {}, "A menu item cannot be both a parent and a child."
        cleaned[child] = parent
    # One level only: a parent may not itself be nested.
    for child, parent in cleaned.items():
        if parent in cleaned:
            return {}, "Menu items can only be nested one level deep."
    return cleaned, None


def _next_item_sort_order(group):
    """The next card position *inside one section*, so every tab starts at 0."""
    last = (
        DigiClassItem.objects.filter(group=group)
        .order_by("-sort_order")
        .values_list("sort_order", flat=True)
        .first()
    )
    return 0 if last is None else last + 1


def _renumber_items(group):
    """Close gaps after a delete so a section's order stays 0, 1, 2…"""
    for index, item in enumerate(
        DigiClassItem.objects.filter(group=group).order_by("sort_order", "id")
    ):
        if item.sort_order != index:
            item.sort_order = index
            item.save(update_fields=["sort_order", "updated_at"])


class WebsiteConfigView(EnvelopeMixin, APIView):
    permission_classes = [IsSuperAdmin]

    EDITABLE_STR = {
        "siteTitle": "site_title",
        "tagline": "tagline",
        "primaryColor": "primary_color",
        "secondaryColor": "secondary_color",
        "footerText": "footer_text",
        "metaTitle": "meta_title",
        "ogImageKey": None,  # handled below (relative path write)
    }
    EDITABLE_URL = {
        "facebook": "facebook_url",
        "youtube": "youtube_url",
        "instagram": "instagram_url",
    }

    def get(self, request):
        return ok(config_data(_config()), message="Website config retrieved")

    def put(self, request):
        cfg = _config()
        payload = request.data or {}
        changed = False
        for key, attr in self.EDITABLE_STR.items():
            if key in payload and attr is not None:
                setattr(cfg, attr, _clean_str(payload[key], 255 if attr != "footer_text" else None))
                changed = True
        for key, attr in self.EDITABLE_URL.items():
            if key in payload:
                setattr(cfg, attr, _clean_str(payload[key], 255))
                changed = True
        if "whatsapp" in payload:
            cfg.whatsapp_number = _clean_str(payload["whatsapp"], 32)
            changed = True
        if "metaDescription" in payload:
            cfg.meta_description = _clean_str(payload["metaDescription"], 1000)
            changed = True
        for key, attr in (
            ("logo", "logo"),
            ("logoFull", "logo_full"),
            ("footerLogo", "footer_logo"),
            ("footerLogoFull", "footer_logo_full"),
            ("favicon", "favicon"),
            ("ogImage", "og_image"),
        ):
            if key in payload:
                path = _clean_str(payload[key], 255)
                old = getattr(cfg, attr)
                setattr(cfg, attr, path)
                changed = True
                if old and old != path:
                    delete_photo(old)
        if "useSeparateFooterLogo" in payload:
            cfg.use_separate_footer_logo = _clean_bool(payload["useSeparateFooterLogo"])
            changed = True
        if "logoMode" in payload:
            mode = _clean_str(payload["logoMode"], 10)
            if mode not in ("icon", "full"):
                return Response(
                    {"success": False, "message": "Unknown logo type.", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
            cfg.logo_mode = mode
            changed = True
        if "themeKey" in payload:
            theme = _clean_str(payload["themeKey"], 32)
            if theme not in ("classic", "modern", "interactive"):
                return Response(
                    {"success": False, "message": "Unknown theme.", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
            cfg.theme_key = theme
            changed = True
        if "isPublished" in payload:
            cfg.is_published = bool(payload["isPublished"])
            changed = True
        if "hiddenNavKeys" in payload:
            keys = _clean_list(payload["hiddenNavKeys"], item_limit=64)
            known = _nav_keys()
            cfg.hidden_nav_keys = [k for k in keys if k in known]
            changed = True
        if "navNesting" in payload:
            cleaned, error = _clean_nav_nesting(
                payload["navNesting"], set(cfg.hidden_nav_keys or [])
            )
            if error:
                return Response(
                    {"success": False, "message": error, "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
            cfg.nav_nesting = cleaned
            changed = True
        if "navLabels" in payload:
            cleaned, error = _clean_nav_labels(payload["navLabels"])
            if error:
                return Response(
                    {"success": False, "message": error, "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
            cfg.nav_labels = cleaned
            changed = True
        if "footerSections" in payload:
            # Footer column toggles: only known keys, bool each; partial
            # updates merge onto the stored map so other keys are untouched.
            incoming = payload.get("footerSections")
            if not isinstance(incoming, dict):
                return Response(
                    {"success": False, "message": "footerSections must be an object.", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
            stored = cfg.footer_sections if isinstance(cfg.footer_sections, dict) else {}
            cfg.footer_sections = {key: stored.get(key, True) for key in FOOTER_SECTION_KEYS}
            for key in FOOTER_SECTION_KEYS:
                if key in incoming:
                    cfg.footer_sections[key] = _clean_bool(incoming[key])
            changed = True
        if changed:
            cfg.save()
            bump()
        return ok(config_data(cfg), message="Website config updated")


class SliderView(EnvelopeMixin, APIView):
    permission_classes = [IsSuperAdmin]

    def get(self, request):
        return ok([slide_data(s) for s in HeroSlide.objects.all()], message="Slides retrieved")

    def post(self, request):
        payload = request.data or {}
        title = _clean_str(payload.get("title"), 255)
        if not title:
            return Response(
                {"success": False, "message": "Title is required.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        slide = HeroSlide.objects.create(
            image=_clean_str(
                payload["image"] if "image" in payload else payload.get("imagePath"), 255
            ),
            title=title,
            eyebrow=_clean_str(payload.get("eyebrow"), 80),
            subtitle=_clean_str(payload.get("subtitle"), 512),
            cta_label=_clean_str(payload.get("ctaLabel"), 64),
            cta_url=_clean_str(payload.get("ctaUrl"), 255),
            secondary_cta_label=_clean_str(payload.get("secondaryCtaLabel"), 64),
            secondary_cta_url=_clean_str(payload.get("secondaryCtaUrl"), 255),
            is_active=payload.get("isActive", True) is not False,
            sort_order=int(payload.get("sortOrder") or 0),
        )
        bump()
        return ok(slide_data(slide), message="Slide created", status=201)


class SliderDetailView(EnvelopeMixin, APIView):
    permission_classes = [IsSuperAdmin]

    def patch(self, request, pk):
        slide = get_object_or_404(HeroSlide, pk=pk)
        payload = request.data or {}
        if "title" in payload and not _clean_str(payload["title"]):
            return Response(
                {"success": False, "message": "Title is required.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        mapping = {
            "title": "title", "eyebrow": "eyebrow", "subtitle": "subtitle",
            "ctaLabel": "cta_label", "ctaUrl": "cta_url",
            "secondaryCtaLabel": "secondary_cta_label",
            "secondaryCtaUrl": "secondary_cta_url", "sortOrder": "sort_order",
        }
        for key, attr in mapping.items():
            if key in payload:
                setattr(slide, attr, payload[key])
        old = slide.image
        # Admin payloads round-trip `imagePath` (the GET name); accept both.
        image_supplied = "image" in payload or "imagePath" in payload
        if image_supplied:
            slide.image = _clean_str(payload.get("image", payload.get("imagePath")), 255)
        if "isActive" in payload:
            slide.is_active = payload["isActive"] is not False
        slide.save()
        if image_supplied and old and old != slide.image:
            delete_photo(old)
        bump()
        return ok(slide_data(slide), message="Slide updated")

    def delete(self, request, pk):
        slide = get_object_or_404(HeroSlide, pk=pk)
        if slide.image:
            delete_photo(slide.image)
        slide.delete()
        bump()
        return ok(None, message="Slide deleted")


class SlideOrderView(EnvelopeMixin, APIView):
    permission_classes = [IsSuperAdmin]

    def put(self, request):
        ids = request.data.get("ids") or []
        for order, slide_id in enumerate([i for i in ids if isinstance(i, int)]):
            HeroSlide.objects.filter(pk=slide_id).update(sort_order=order)
        bump()
        return ok(None, message="Slides reordered")


class StatView(EnvelopeMixin, APIView):
    permission_classes = [IsSuperAdmin]

    def get(self, request):
        return ok([stat_data(s) for s in SiteStat.objects.all()], message="Stats retrieved")

    def post(self, request):
        payload = request.data or {}
        label = _clean_str(payload.get("label"), 64)
        value = _clean_str(payload.get("value"), 32)
        if not label or not value:
            return Response(
                {"success": False, "message": "Label and value are required.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        stat = SiteStat.objects.create(
            label=label,
            value=value,
            icon=_clean_str(payload.get("icon"), 32),
            is_active=payload.get("isActive", True) is not False,
            sort_order=int(payload.get("sortOrder") or 0),
        )
        bump()
        return ok(stat_data(stat), message="Stat created", status=201)


class StatDetailView(EnvelopeMixin, APIView):
    permission_classes = [IsSuperAdmin]

    def patch(self, request, pk):
        stat = get_object_or_404(SiteStat, pk=pk)
        payload = request.data or {}
        for key, attr in (("label", "label"), ("value", "value"), ("icon", "icon"), ("sortOrder", "sort_order")):
            if key in payload:
                setattr(stat, attr, payload[key])
        if "isActive" in payload:
            stat.is_active = payload["isActive"] is not False
        stat.save()
        bump()
        return ok(stat_data(stat), message="Stat updated")

    def delete(self, request, pk):
        get_object_or_404(SiteStat, pk=pk).delete()
        bump()
        return ok(None, message="Stat deleted")


class NoticeView(EnvelopeMixin, APIView):
    """Scrolling notice-bar items: list + create."""

    permission_classes = [IsWebsiteCmsUser]

    def get(self, request):
        return ok(
            [notice_data(n) for n in SiteNotice.objects.all()],
            message="Notices retrieved",
        )

    def post(self, request):
        payload = request.data or {}
        text = _clean_str(payload.get("text"), 200)
        if not text:
            return Response(
                {"success": False, "message": "Notice text is required.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        notice = SiteNotice.objects.create(
            text=text,
            url=_clean_str(payload.get("url"), 255),
            is_active=payload.get("isActive", True) is not False,
            sort_order=_safe_int(payload.get("sortOrder"), 0),
        )
        bump()
        return ok(notice_data(notice), message="Notice created", status=201)


class NoticeDetailView(EnvelopeMixin, APIView):
    permission_classes = [IsWebsiteCmsUser]

    def patch(self, request, pk):
        notice = get_object_or_404(SiteNotice, pk=pk)
        payload = request.data or {}
        if "text" in payload:
            text = _clean_str(payload["text"], 200)
            if not text:
                return Response(
                    {"success": False, "message": "Notice text is required.", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
            notice.text = text
        if "url" in payload:
            notice.url = _clean_str(payload["url"], 255)
        if "isActive" in payload:
            notice.is_active = payload["isActive"] is not False
        if "sortOrder" in payload:
            notice.sort_order = _safe_int(payload["sortOrder"], 0)
        notice.save()
        bump()
        return ok(notice_data(notice), message="Notice updated")

    def delete(self, request, pk):
        get_object_or_404(SiteNotice, pk=pk).delete()
        bump()
        return ok(None, message="Notice deleted")


class NewsEventView(EnvelopeMixin, APIView):
    """Website → News & Events tab: cards of the public ``/notices`` board.

    These rows are the site's only news/event source (the school-management
    Notice & Events module stays internal), so every write bumps the content
    version to rotate the public ETag.
    """

    permission_classes = [IsWebsiteCmsUser]

    def get(self, request):
        rows = SiteNewsEvent.objects.order_by("-event_date", "-id")
        # Standard {items, pagination} page (page/perPage query params), the
        # same contract the school frontend's AppPagination component expects.
        paginator = EnvelopePagination()
        page = paginator.paginate_queryset(rows, request, view=self)
        if page is None:
            return ok(
                [news_event_admin_data(row) for row in rows],
                message="News & events retrieved",
            )
        return paginator.get_paginated_response(
            [news_event_admin_data(row) for row in page]
        )

    def post(self, request):
        payload = request.data or {}
        title = _clean_str(payload.get("title"), 255)
        if not title:
            return Response(
                {"success": False, "message": "Title is required.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        kind = _clean_str(payload.get("type") or "", 10)
        if kind and kind not in SiteNewsEvent.Kind.values:
            return Response(
                {"success": False, "message": "Unknown type.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        event_date = _as_date(payload.get("eventDate")) or datetime.today().date()
        row = SiteNewsEvent.objects.create(
            title=title,
            description=_clean_str(payload.get("description"), None),
            event_date=event_date,
            type=kind or SiteNewsEvent.Kind.NOTICE,
            location=_clean_str(payload.get("location"), 128),
            image=_clean_str(payload.get("image"), 255),
            is_published=_clean_bool(payload.get("isPublished", False)),
        )
        bump()
        return ok(news_event_admin_data(row), message="News & event created", status=201)


class NewsEventDetailView(EnvelopeMixin, APIView):
    permission_classes = [IsWebsiteCmsUser]

    def patch(self, request, pk):
        row = get_object_or_404(SiteNewsEvent, pk=pk)
        payload = request.data or {}
        if "title" in payload:
            title = _clean_str(payload["title"], 255)
            if not title:
                return Response(
                    {"success": False, "message": "Title is required.", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
            row.title = title
        if "description" in payload:
            row.description = _clean_str(payload["description"], None)
        if "eventDate" in payload:
            event_date = _as_date(payload["eventDate"])
            if event_date is None:
                return Response(
                    {"success": False, "message": "A valid date is required.", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
            row.event_date = event_date
        if "type" in payload:
            kind = _clean_str(payload["type"], 10)
            if kind not in SiteNewsEvent.Kind.values:
                return Response(
                    {"success": False, "message": "Unknown type.", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
            row.type = kind
        if "location" in payload:
            row.location = _clean_str(payload["location"], 128)
        if "image" in payload:
            old = row.image
            row.image = _clean_str(payload["image"], 255)
            if old and old != row.image:
                delete_photo(old)
        if "isPublished" in payload:
            row.is_published = _clean_bool(payload["isPublished"])
        row.save()
        bump()
        return ok(news_event_admin_data(row), message="News & event updated")

    def delete(self, request, pk):
        row = get_object_or_404(SiteNewsEvent, pk=pk)
        if row.image:
            delete_photo(row.image)
        row.delete()
        bump()
        return ok(None, message="News & event deleted")


class FeatureView(EnvelopeMixin, APIView):
    """Why-choose-us cards."""

    permission_classes = [IsWebsiteCmsUser]

    def get(self, request):
        return ok([feature_data(f) for f in SiteFeature.objects.all()], message="Features retrieved")

    def post(self, request):
        payload = request.data or {}
        title = _clean_str(payload.get("title"), 255)
        if not title:
            return Response(
                {"success": False, "message": "Title is required.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        feature = SiteFeature.objects.create(
            icon=_clean_str(payload.get("icon"), 32),
            title=title,
            body=_clean_str(payload.get("body"), 2000),
            is_active=_clean_bool(payload.get("isActive", True)),
            sort_order=_safe_int(payload.get("sortOrder"), _next_sort_order(SiteFeature)),
        )
        bump()
        return ok(feature_data(feature), message="Feature created", status=201)


class FeatureDetailView(EnvelopeMixin, APIView):
    permission_classes = [IsWebsiteCmsUser]

    def patch(self, request, pk):
        feature = get_object_or_404(SiteFeature, pk=pk)
        payload = request.data or {}
        if "title" in payload:
            title = _clean_str(payload["title"], 255)
            if not title:
                return Response(
                    {"success": False, "message": "Title is required.", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
            feature.title = title
        if "icon" in payload:
            feature.icon = _clean_str(payload["icon"], 32)
        if "body" in payload:
            feature.body = _clean_str(payload["body"], 2000)
        if "isActive" in payload:
            feature.is_active = _clean_bool(payload["isActive"])
        if "sortOrder" in payload:
            feature.sort_order = _safe_int(payload["sortOrder"], feature.sort_order)
        feature.save()
        bump()
        return ok(feature_data(feature), message="Feature updated")

    def delete(self, request, pk):
        get_object_or_404(SiteFeature, pk=pk).delete()
        bump()
        return ok(None, message="Feature deleted")


class TestimonialView(EnvelopeMixin, APIView):
    permission_classes = [IsWebsiteCmsUser]

    def get(self, request):
        return ok(
            [testimonial_data(t) for t in SiteTestimonial.objects.all()],
            message="Testimonials retrieved",
        )

    def post(self, request):
        payload = request.data or {}
        quote = _clean_str(payload.get("quote"), 2000)
        name = _clean_str(payload.get("name"), 255)
        if not quote or not name:
            return Response(
                {"success": False, "message": "Quote and name are required.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        testimonial = SiteTestimonial.objects.create(
            quote=quote,
            name=name,
            role=_clean_str(payload.get("role"), 128),
            photo=_clean_str(payload.get("photo"), 255),
            is_active=_clean_bool(payload.get("isActive", True)),
            sort_order=_safe_int(payload.get("sortOrder"), _next_sort_order(SiteTestimonial)),
        )
        bump()
        return ok(testimonial_data(testimonial), message="Testimonial created", status=201)


class TestimonialDetailView(EnvelopeMixin, APIView):
    permission_classes = [IsWebsiteCmsUser]

    def patch(self, request, pk):
        testimonial = get_object_or_404(SiteTestimonial, pk=pk)
        payload = request.data or {}
        if "quote" in payload:
            quote = _clean_str(payload["quote"], 2000)
            if not quote:
                return Response(
                    {"success": False, "message": "Quote is required.", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
            testimonial.quote = quote
        if "name" in payload:
            name = _clean_str(payload["name"], 255)
            if not name:
                return Response(
                    {"success": False, "message": "Name is required.", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
            testimonial.name = name
        if "role" in payload:
            testimonial.role = _clean_str(payload["role"], 128)
        if "photo" in payload or "photoPath" in payload:
            old = testimonial.photo
            testimonial.photo = _clean_str(
                payload.get("photo", payload.get("photoPath")), 255
            )
            if old and old != testimonial.photo:
                delete_photo(old)
        if "isActive" in payload:
            testimonial.is_active = _clean_bool(payload["isActive"])
        if "sortOrder" in payload:
            testimonial.sort_order = _safe_int(payload["sortOrder"], testimonial.sort_order)
        testimonial.save()
        bump()
        return ok(testimonial_data(testimonial), message="Testimonial updated")

    def delete(self, request, pk):
        testimonial = get_object_or_404(SiteTestimonial, pk=pk)
        if testimonial.photo:
            delete_photo(testimonial.photo)
        testimonial.delete()
        bump()
        return ok(None, message="Testimonial deleted")


class FaqView(EnvelopeMixin, APIView):
    permission_classes = [IsWebsiteCmsUser]

    def get(self, request):
        return ok([faq_data(f) for f in SiteFaq.objects.all()], message="FAQs retrieved")

    def post(self, request):
        payload = request.data or {}
        question = _clean_str(payload.get("question"), 255)
        answer = _clean_str(payload.get("answer"), 5000)
        if not question or not answer:
            return Response(
                {"success": False, "message": "Question and answer are required.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        faq = SiteFaq.objects.create(
            question=question,
            answer=answer,
            is_active=_clean_bool(payload.get("isActive", True)),
            sort_order=_safe_int(payload.get("sortOrder"), _next_sort_order(SiteFaq)),
        )
        bump()
        return ok(faq_data(faq), message="FAQ created", status=201)


class FaqDetailView(EnvelopeMixin, APIView):
    permission_classes = [IsWebsiteCmsUser]

    def patch(self, request, pk):
        faq = get_object_or_404(SiteFaq, pk=pk)
        payload = request.data or {}
        if "question" in payload:
            question = _clean_str(payload["question"], 255)
            if not question:
                return Response(
                    {"success": False, "message": "Question is required.", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
            faq.question = question
        if "answer" in payload:
            answer = _clean_str(payload["answer"], 5000)
            if not answer:
                return Response(
                    {"success": False, "message": "Answer is required.", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
            faq.answer = answer
        if "isActive" in payload:
            faq.is_active = _clean_bool(payload["isActive"])
        if "sortOrder" in payload:
            faq.sort_order = _safe_int(payload["sortOrder"], faq.sort_order)
        faq.save()
        bump()
        return ok(faq_data(faq), message="FAQ updated")

    def delete(self, request, pk):
        get_object_or_404(SiteFaq, pk=pk).delete()
        bump()
        return ok(None, message="FAQ deleted")


class HomeContentView(EnvelopeMixin, APIView):
    permission_classes = [IsSuperAdmin]

    def get(self, request):
        return ok(home_data(HomeContent.objects.filter(pk=1).first()), message="Home content retrieved")

    def put(self, request):
        home = HomeContent.objects.filter(pk=1).first() or HomeContent(pk=1)
        payload = request.data or {}
        mapping = {
            "statsHeading": "stats_heading",
            "statsBody": "stats_body",
            "aboutEyebrow": "about_eyebrow",
            "aboutHeading": "about_heading",
            "aboutBody": "about_body",
            "aboutCtaLabel": "about_cta_label",
            "aboutCtaUrl": "about_cta_url",
            "messageTeaserHeading": "message_teaser_heading",
            "messageTeaserCtaLabel": "message_teaser_cta_label",
            "messageTeaserCtaUrl": "message_teaser_cta_url",
            "galleryHeading": "gallery_heading",
            "ctaHeading": "cta_heading",
            "ctaBody": "cta_body",
            "ctaLabel": "cta_label",
            "ctaUrl": "cta_url",
            "campusHeading": "campus_heading",
            "campusBody": "campus_body",
            "mapHeading": "map_heading",
            "mapBody": "map_body",
            "mapUrl": "map_url",
            "admissionHeading": "admission_heading",
            "admissionBody": "admission_body",
            "featuresHeading": "features_heading",
            "featuresBody": "features_body",
            "noticeBoardHeading": "notice_board_heading",
            "noticeBoardBody": "notice_board_body",
            "testimonialsHeading": "testimonials_heading",
            "testimonialsBody": "testimonials_body",
            "faqHeading": "faq_heading",
            "faqBody": "faq_body",
        }
        for key, attr in mapping.items():
            if key in payload:
                setattr(home, attr, _clean_str(payload[key]))
        if "messageTeaserRole" in payload:
            role = _clean_str(payload["messageTeaserRole"], 40)
            if role != "" and not SiteMessage.objects.filter(role=role).exists():
                return Response(
                    {"success": False, "message": "Unknown message teaser role.", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
            home.message_teaser_role = role
        if "galleryLimit" in payload:
            try:
                home.gallery_limit = max(1, min(int(payload["galleryLimit"]), 24))
            except (TypeError, ValueError):
                pass
        if "noticeBoardLimit" in payload:
            try:
                home.notice_board_limit = max(1, min(int(payload["noticeBoardLimit"]), 12))
            except (TypeError, ValueError):
                pass
        if "heroMode" in payload:
            mode = _clean_str(payload["heroMode"], 10)
            if mode not in ("slider", "single"):
                return Response(
                    {"success": False, "message": "Unknown hero mode.", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
            home.hero_mode = mode
        if "heroInterval" in payload:
            try:
                home.hero_interval = max(2, min(int(payload["heroInterval"]), 20))
            except (TypeError, ValueError):
                pass
        if "aboutImage" in payload:
            self._replace(home, "about_image", payload["aboutImage"])
        if "ctaImage" in payload:
            self._replace(home, "cta_image", payload["ctaImage"])
        if "mapEmbed" in payload:
            home.map_embed = _sanitise_map_embed(payload["mapEmbed"])
        if "mapCampusId" in payload:
            raw = payload["mapCampusId"]
            campus = None
            if raw not in (None, "", 0, "0"):
                try:
                    campus = Campus.objects.filter(pk=int(raw)).first()
                except (TypeError, ValueError):
                    campus = None
            # Older rows may predate the auto-resolve: fill it in now so the
            # public map works without re-saving the campus itself.
            if campus and not campus.map_embed and campus.map_url:
                campus.map_embed = resolve_map_embed(campus.map_url)
                campus.save()
            home.map_campus = campus
        if "sections" in payload:
            sections = payload.get("sections")
            if not isinstance(sections, dict):
                return Response(
                    {"success": False, "message": "sections must be an object.", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
            for key, attr in HOME_SECTION_FLAGS.items():
                if key in sections:
                    setattr(home, attr, _clean_bool(sections[key]))
        if "sectionOrder" in payload:
            raw_order = payload.get("sectionOrder")
            if not isinstance(raw_order, list):
                return Response(
                    {"success": False, "message": "sectionOrder must be a list.", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
            home.section_order = normalise_home_section_order(raw_order)
        home.save()
        bump()
        return ok(home_data(home), message="Home content updated")

    @staticmethod
    def _replace(obj, attr, value):
        old = getattr(obj, attr)
        new = _clean_str(value, 255)
        setattr(obj, attr, new)
        if old and old != new:
            delete_photo(old)


class CampusView(EnvelopeMixin, APIView):
    permission_classes = [IsWebsiteCmsUser]

    def get(self, request):
        return ok([campus_data(c) for c in Campus.objects.all()], message="Campuses retrieved")

    def post(self, request):
        payload = request.data or {}
        name = _clean_str(payload.get("name"), 255)
        if not name:
            return Response(
                {"success": False, "message": "Name is required.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        campus = Campus.objects.create(
            name=name,
            address=_clean_str(payload.get("address"), 512),
            phone=_clean_str(payload.get("phone"), 64),
            email=_clean_str(payload.get("email"), 254),
            image=_clean_str(
                payload["image"] if "image" in payload else payload.get("imagePath"), 255
            ),
            map_url=_clean_str(payload.get("mapUrl"), 255),
            map_embed=resolve_map_embed(_clean_str(payload.get("mapUrl"), 255)),
            facilities=_clean_list(payload.get("facilities")),
            is_main=payload.get("isMain") is True,
            is_active=payload.get("isActive", True) is not False,
            sort_order=int(payload.get("sortOrder") or 0),
        )
        bump()
        return ok(campus_data(campus), message="Campus created", status=201)


class CampusDetailView(EnvelopeMixin, APIView):
    permission_classes = [IsWebsiteCmsUser]

    def patch(self, request, pk):
        campus = get_object_or_404(Campus, pk=pk)
        payload = request.data or {}
        for key, attr in (
            ("name", "name"), ("address", "address"), ("phone", "phone"),
            ("email", "email"), ("mapUrl", "map_url"),
        ):
            if key in payload:
                setattr(campus, attr, _clean_str(payload[key]))
        if "facilities" in payload:
            campus.facilities = _clean_list(payload["facilities"])
        if "isMain" in payload:
            campus.is_main = payload["isMain"] is True
        if "isActive" in payload:
            campus.is_active = payload["isActive"] is not False
        if "sortOrder" in payload:
            campus.sort_order = int(payload["sortOrder"] or 0)
        # A changed share link gets re-resolved into an embeddable URL.
        if "mapUrl" in payload:
            campus.map_embed = resolve_map_embed(campus.map_url)
        old = campus.image
        # Admin payloads round-trip `imagePath` (the GET name); accept both.
        image_supplied = "image" in payload or "imagePath" in payload
        if image_supplied:
            campus.image = _clean_str(payload.get("image", payload.get("imagePath")), 255)
        campus.save()
        if image_supplied and old and old != campus.image:
            delete_photo(old)
        bump()
        return ok(campus_data(campus), message="Campus updated")

    def delete(self, request, pk):
        campus = get_object_or_404(Campus, pk=pk)
        if campus.image:
            delete_photo(campus.image)
        campus.delete()
        bump()
        return ok(None, message="Campus deleted")


class CommitteeView(EnvelopeMixin, APIView):
    permission_classes = [IsWebsiteCmsUser]

    def get(self, request):
        return ok(
            [committee_member_data(m) for m in CommitteeMember.objects.all()],
            message="Committee members retrieved",
        )

    def post(self, request):
        payload = request.data or {}
        position = _clean_str(payload.get("position"), 128)
        name = _clean_str(payload.get("name"), 255)
        if not position or not name:
            return Response(
                {
                    "success": False,
                    "message": "Position and name are required.",
                    "errors": {},
                },
                status=HTTP_400_BAD_REQUEST,
            )
        member = CommitteeMember.objects.create(
            position=position,
            name=name,
            designation=_clean_str(payload.get("designation"), 255),
            phone=_clean_str(payload.get("phone"), 64),
            email=_clean_str(payload.get("email"), 254),
            note=_clean_str(payload.get("note"), 2000),
            photo=_clean_str(payload.get("photo"), 255),
            is_active=payload.get("isActive", True) is not False,
            sort_order=_safe_int(payload.get("sortOrder")),
            tree_level=max(1, min(9, _safe_int(payload.get("treeLevel"), 1))),
        )
        bump()
        return ok(committee_member_data(member), message="Committee member created", status=201)


class CommitteeDetailView(EnvelopeMixin, APIView):
    permission_classes = [IsWebsiteCmsUser]

    def patch(self, request, pk):
        member = get_object_or_404(CommitteeMember, pk=pk)
        payload = request.data or {}
        for key, attr, limit in (
            ("position", "position", 128),
            ("name", "name", 255),
            ("designation", "designation", 255),
            ("phone", "phone", 64),
            ("email", "email", 254),
            ("note", "note", 2000),
        ):
            if key in payload:
                setattr(member, attr, _clean_str(payload[key], limit))
        if not member.position or not member.name:
            return Response(
                {
                    "success": False,
                    "message": "Position and name are required.",
                    "errors": {},
                },
                status=HTTP_400_BAD_REQUEST,
            )
        if "isActive" in payload:
            member.is_active = payload["isActive"] is not False
        if "sortOrder" in payload:
            member.sort_order = _safe_int(payload["sortOrder"])
        if "treeLevel" in payload:
            member.tree_level = max(1, min(9, _safe_int(payload["treeLevel"], 1)))
        old = member.photo
        if "photo" in payload:
            member.photo = _clean_str(payload["photo"], 255)
        member.save()
        if "photo" in payload and old and old != member.photo:
            delete_photo(old)
        bump()
        return ok(committee_member_data(member), message="Committee member updated")

    def delete(self, request, pk):
        member = get_object_or_404(CommitteeMember, pk=pk)
        if member.photo:
            delete_photo(member.photo)
        member.delete()
        bump()
        return ok(None, message="Committee member deleted")


# Editable trustee fields shared by create and update: (payload key, model
# attr, max length). ``career``/``message`` are long-form plain text.
TRUSTEE_TEXT_FIELDS = (
    ("position", "position", 128),
    ("name", "name", 255),
    ("designation", "designation", 255),
    ("phone", "phone", 64),
    ("email", "email", 254),
    ("note", "note", 2000),
    ("career", "career", 20000),
    ("message", "message", 20000),
)


def _trustee_slug(payload, trustee=None):
    """Normalise an optional slug from the panel (``""`` → auto from name).

    Returns ``(slug, error)``; uniques are resolved by ``Trustee.save()``.
    """
    from .models import trustee_slug_base

    raw = _clean_str(payload.get("slug"), 140).lower()
    if not raw:
        return "", None
    cleaned = slugify(raw)
    if not cleaned:
        return "", "Slug may only contain letters, numbers and dashes."
    if not (1 <= len(cleaned) <= 130):
        return "", "Slug must be 1–130 characters."
    if cleaned in ("board-of-trustees", "trustees", "trustee"):
        return "", "That slug is reserved for the trustees pages."
    qs = Trustee.objects.filter(slug=cleaned)
    if trustee is not None and trustee.pk:
        qs = qs.exclude(pk=trustee.pk)
    # Only exact clashes are errors; ``save()`` suffixes similarity clashes.
    if qs.exists():
        return "", "Another trustee already uses this slug."
    return trustee_slug_base(trustee or Trustee(name=""), cleaned), None


def _trustee_payload_error(payload):
    if not _clean_str(payload.get("position"), 128) or not _clean_str(payload.get("name"), 255):
        return "Position and name are required."
    return None


class TrusteeView(EnvelopeMixin, APIView):
    permission_classes = [IsWebsiteCmsUser]

    def get(self, request):
        return ok(
            [trustee_detail_data(t) for t in Trustee.objects.all()],
            message="Trustees retrieved",
        )

    def post(self, request):
        payload = request.data or {}
        error = _trustee_payload_error(payload)
        if error:
            return Response(
                {"success": False, "message": error, "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        slug, error = _trustee_slug(payload)
        if error:
            return Response(
                {"success": False, "message": error, "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        trustee = Trustee(
            slug=slug,
            is_active=payload.get("isActive", True) is not False,
            sort_order=_safe_int(payload.get("sortOrder")),
            tree_level=max(1, min(9, _safe_int(payload.get("treeLevel"), 1))),
            photo=_clean_str(payload.get("photo"), 255),
        )
        for key, attr, limit in TRUSTEE_TEXT_FIELDS:
            setattr(trustee, attr, _clean_str(payload.get(key), limit))
        trustee.save()
        bump()
        return ok(trustee_detail_data(trustee), message="Trustee created", status=201)


class TrusteeDetailView(EnvelopeMixin, APIView):
    permission_classes = [IsWebsiteCmsUser]

    def patch(self, request, pk):
        trustee = get_object_or_404(Trustee, pk=pk)
        payload = request.data or {}
        if "slug" in payload:
            slug, error = _trustee_slug(payload, trustee)
            if error:
                return Response(
                    {"success": False, "message": error, "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
            trustee.slug = slug
        for key, attr, limit in TRUSTEE_TEXT_FIELDS:
            if key in payload:
                setattr(trustee, attr, _clean_str(payload[key], limit))
        if not trustee.position or not trustee.name:
            return Response(
                {
                    "success": False,
                    "message": "Position and name are required.",
                    "errors": {},
                },
                status=HTTP_400_BAD_REQUEST,
            )
        if "isActive" in payload:
            trustee.is_active = payload["isActive"] is not False
        if "sortOrder" in payload:
            trustee.sort_order = _safe_int(payload["sortOrder"])
        if "treeLevel" in payload:
            trustee.tree_level = max(1, min(9, _safe_int(payload["treeLevel"], 1)))
        old = trustee.photo
        if "photo" in payload:
            trustee.photo = _clean_str(payload["photo"], 255)
        trustee.save()
        if "photo" in payload and old and old != trustee.photo:
            delete_photo(old)
        bump()
        return ok(trustee_detail_data(trustee), message="Trustee updated")

    def delete(self, request, pk):
        trustee = get_object_or_404(Trustee, pk=pk)
        if trustee.photo:
            delete_photo(trustee.photo)
        trustee.delete()
        bump()
        return ok(None, message="Trustee deleted")


class AboutContentView(EnvelopeMixin, APIView):
    permission_classes = [IsWebsiteCmsUser]

    def get(self, request):
        return ok(about_data(AboutContent.objects.filter(pk=1).first()), message="About content retrieved")

    def put(self, request):
        about = AboutContent.objects.filter(pk=1).first() or AboutContent(pk=1)
        payload = request.data or {}
        for key, attr in (
            ("eyebrow", "eyebrow"), ("heading", "heading"), ("intro", "intro"),
            ("history", "history"), ("mission", "mission"), ("vision", "vision"),
            ("establishedYear", "established_year"),
        ):
            if key in payload:
                setattr(about, attr, _clean_str(payload[key]))
        # Values / extra sections may be [{title, body}] or plain strings —
        # both are normalised to the dict shape.
        for field in ("values", "sections"):
            if field not in payload:
                continue
            raw = payload[field]
            if not isinstance(raw, list):
                continue
            rows = []
            for row in raw[:20]:
                if isinstance(row, dict):
                    title = _clean_str(row.get("title"), 255)
                    body = _clean_str(row.get("body"), 2000)
                    if title:
                        rows.append({"title": title, "body": body})
                elif isinstance(row, str) and row.strip():
                    rows.append({"title": row.strip()[:255], "body": ""})
            setattr(about, field, rows)
        old = about.image
        if "image" in payload:
            about.image = _clean_str(payload["image"], 255)
        about.save()
        if "image" in payload and old and old != about.image:
            delete_photo(old)
        bump()
        return ok(about_data(about), message="About content updated")


class MessagesView(EnvelopeMixin, APIView):
    """The school's people messages, shown first-to-last on /messages."""

    permission_classes = [IsWebsiteCmsUser]

    def get(self, request):
        rows = SiteMessage.objects.all() if request.query_params.get("all") else SiteMessage.objects.filter(is_active=True)
        return ok([message_data(m) for m in rows], message="Messages retrieved")

    def post(self, request):
        payload = request.data or {}
        name = _clean_str(payload.get("name"), 255)
        body = _clean_str(payload.get("body"))
        if not name or not body:
            return Response(
                {"success": False, "message": "Name and message body are required.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        # Roles are no longer a fixed pair. Sending an id saves that exact row;
        # saves without an id still upsert one row per role (how the legacy
        # chairperson/principal tabs worked), while a fresh role sprawns a new
        # row with a slug derived from the designation or name.
        role = slugify(str(payload.get("role") or ""))[:64]
        if payload.get("id"):
            row = SiteMessage.objects.filter(pk=payload["id"]).first()
            if not row:
                return Response(
                    {"success": False, "message": "Message not found.", "errors": {}},
                    status=HTTP_404_NOT_FOUND,
                )
            if role:
                row.role = role
        else:
            if not role:
                role = slugify(_clean_str(payload.get("designation"), 255) or name)[:64] or "message"
            # One row per role keeps saves idempotent — repeatable "Chairperson"
            # saves never grow duplicate chairpersons.
            row = SiteMessage.objects.filter(role=role).first() or SiteMessage(role=role)
        row.name = name
        row.designation = _clean_str(payload.get("designation"), 255)
        old = row.photo
        row.photo = _clean_str(payload.get("photo"), 255)
        row.body = body
        row.is_active = payload.get("isActive", True) is not False
        # Explicit order wins; updates without one keep their place; new rows
        # join at the end of the board.
        if "sortOrder" in payload:
            try:
                row.sort_order = max(0, int(payload["sortOrder"]))
            except (TypeError, ValueError):
                pass
        elif not row.pk:
            last = SiteMessage.objects.aggregate(db_models.Max("sort_order"))["sort_order__max"]
            row.sort_order = (last or 0) + 1
        row.save()
        if old and old != row.photo:
            delete_photo(old)
        bump()
        return ok(message_data(row), message="Message saved", status=201)


class MessageDetailView(EnvelopeMixin, APIView):
    permission_classes = [IsWebsiteCmsUser]

    def patch(self, request, pk):
        row = get_object_or_404(SiteMessage, pk=pk)
        payload = request.data or {}
        for key, attr in (("name", "name"), ("designation", "designation"), ("body", "body")):
            if key in payload:
                setattr(row, attr, _clean_str(payload[key]))
        if "isActive" in payload:
            row.is_active = payload["isActive"] is not False
        old = row.photo
        if "photo" in payload:
            row.photo = _clean_str(payload["photo"], 255)
        row.save()
        if old and old != row.photo:
            delete_photo(old)
        bump()
        return ok(message_data(row), message="Message updated")

    def delete(self, request, pk):
        row = get_object_or_404(SiteMessage, pk=pk)
        if row.photo:
            delete_photo(row.photo)
        row.delete()
        bump()
        return ok(None, message="Message deleted")


class PageCopyView(EnvelopeMixin, APIView):
    """Hero titles/leads for the hardcoded-heading public pages (notices,
    gallery, messages, committee, board of trustees, contact). Blank fields
    keep the in-code defaults on the site."""
    permission_classes = [IsWebsiteCmsUser]

    FIELDS = (
        ("noticesHeading", "notices_heading"),
        ("noticesLead", "notices_lead"),
        ("galleryHeading", "gallery_heading"),
        ("galleryLead", "gallery_lead"),
        ("messagesHeading", "messages_heading"),
        ("committeeHeading", "committee_heading"),
        ("committeeLead", "committee_lead"),
        ("trusteesHeading", "trustees_heading"),
        ("trusteesLead", "trustees_lead"),
        ("contactHeading", "contact_heading"),
    )

    def get(self, request):
        copy = WebPageCopy.objects.filter(pk=1).first() or WebPageCopy(pk=1)
        return ok(page_copy_data(copy), message="Page copy retrieved")

    def post(self, request):
        copy = WebPageCopy.objects.filter(pk=1).first() or WebPageCopy(pk=1)
        payload = request.data or {}
        for key, attr in self.FIELDS:
            if key in payload:
                setattr(copy, attr, _clean_str(payload[key]))
        copy.save()
        bump()
        return ok(page_copy_data(copy), message="Page copy updated")


class AdmissionContentView(EnvelopeMixin, APIView):
    permission_classes = [IsWebsiteCmsUser]

    def get(self, request):
        return ok(admission_data(AdmissionContent.objects.filter(pk=1).first()), message="Admission content retrieved")

    def put(self, request):
        admission = AdmissionContent.objects.filter(pk=1).first() or AdmissionContent(pk=1)
        payload = request.data or {}
        for key, attr in (
            ("heading", "heading"), ("intro", "intro"), ("feeNote", "fee_note"),
            ("applyUrl", "apply_url"),
        ):
            if key in payload:
                setattr(admission, attr, _clean_str(payload[key]))
        if "requirements" in payload:
            admission.requirements = _clean_list(payload["requirements"])
        if "steps" in payload:
            admission.steps = _clean_steps(payload["steps"])
        if "deadline" in payload:
            raw = _clean_str(payload["deadline"], 10)
            if raw:
                try:
                    admission.deadline = datetime.strptime(raw, "%Y-%m-%d").date()
                except ValueError:
                    return Response(
                        {"success": False, "message": "Deadline must be YYYY-MM-DD.", "errors": {}},
                        status=HTTP_400_BAD_REQUEST,
                    )
            else:
                admission.deadline = None
        old = admission.image
        if "image" in payload:
            admission.image = _clean_str(payload["image"], 255)
        old_brochure = admission.brochure
        if "brochure" in payload:
            admission.brochure = _clean_str(payload["brochure"], 255)
        admission.save()
        if old and old != admission.image:
            delete_photo(old)
        if old_brochure and old_brochure != admission.brochure:
            delete_photo(old_brochure)
        bump()
        return ok(admission_data(admission), message="Admission content updated")


class DigiClassContentView(EnvelopeMixin, APIView):
    permission_classes = [IsWebsiteCmsUser]

    def get(self, request):
        items = (
            DigiClassItem.objects.filter(is_active=True)
            if not request.query_params.get("all")
            else DigiClassItem.objects.all()
        )
        content = DigiClassContent.objects.filter(pk=1).first()
        sections = DigiClassSection.objects.all()
        payload = digi_class_data(
            content,
            items=[digi_item_data(i) for i in items],
            sections=[digi_section_data(s) for s in sections],
        )
        return ok(payload, message="Digital Class content retrieved")

    def put(self, request):
        content = DigiClassContent.objects.filter(pk=1).first() or DigiClassContent(pk=1)
        payload = request.data or {}
        for key, attr in (("heading", "heading"), ("intro", "intro"), ("body", "body"), ("videoUrl", "video_url")):
            if key in payload:
                setattr(content, attr, _clean_str(payload[key]))
        old = content.image
        if "image" in payload:
            content.image = _clean_str(payload["image"], 255)
        content.save()
        if old and old != content.image:
            delete_photo(old)
        bump()
        sections = DigiClassSection.objects.all()
        return ok(
            digi_class_data(content, sections=[digi_section_data(s) for s in sections]),
            message="Digital Class content updated",
        )


class DigiItemView(EnvelopeMixin, APIView):
    permission_classes = [IsWebsiteCmsUser]

    def get(self, request):
        items = DigiClassItem.objects.all()
        return ok(
            [digi_item_data(i) for i in items], message="Digital Class items retrieved"
        )

    def post(self, request):
        payload = request.data or {}
        title = _clean_str(payload.get("title"), 255)
        if not title:
            return Response(
                {"success": False, "message": "Title is required.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        raw_order = payload.get("sortOrder")
        group = _digi_item_group(payload.get("group"))
        item = DigiClassItem.objects.create(
            title=title,
            description=_clean_str(payload.get("description")),
            image=_clean_str(payload.get("image"), 255),
            link=_clean_str(payload.get("link"), 255),
            category=_clean_str(payload.get("category"), 64),
            group=group,
            is_active=payload.get("isActive", True) is not False,
            sort_order=(
                _safe_int(raw_order)
                if raw_order not in (None, "")
                else _next_item_sort_order(group)
            ),
        )
        bump()
        data = digi_class_data(DigiClassContent.objects.filter(pk=1).first())
        return ok(data, message="Item created", status=201)


class DigiItemDetailView(EnvelopeMixin, APIView):
    permission_classes = [IsWebsiteCmsUser]

    def patch(self, request, pk):
        item = get_object_or_404(DigiClassItem, pk=pk)
        payload = request.data or {}
        for key, attr in (
            ("title", "title"), ("description", "description"), ("link", "link"),
            ("category", "category"), ("sortOrder", "sort_order"),
        ):
            if key in payload:
                setattr(item, attr, _clean_str(payload[key]) if attr != "sort_order" else payload[key])
        old_group = item.group
        if "group" in payload:
            new_group = _digi_item_group(payload["group"])
            item.group = new_group
            # Moving a card between sections puts it at the end of the target
            # section instead of reusing a position from the old one.
            if new_group != old_group and "sortOrder" not in payload:
                item.sort_order = _next_item_sort_order(new_group)
        if "isActive" in payload:
            item.is_active = payload["isActive"] is not False
        old = item.image
        if "image" in payload:
            item.image = _clean_str(payload["image"], 255)
        item.save()
        if item.group != old_group:
            _renumber_items(old_group)
        if old and old != item.image:
            delete_photo(old)
        bump()
        return ok(digi_item_data(item), message="Item updated")

    def delete(self, request, pk):
        item = get_object_or_404(DigiClassItem, pk=pk)
        group = item.group
        if item.image:
            delete_photo(item.image)
        item.delete()
        _renumber_items(group)
        bump()
        return ok(None, message="Item deleted")


class DigiSectionView(EnvelopeMixin, APIView):
    permission_classes = [IsWebsiteCmsUser]

    def get(self, request):
        sections = DigiClassSection.objects.all()
        return ok(
            [digi_section_data(s) for s in sections], message="Sections retrieved"
        )

    def post(self, request):
        payload = request.data or {}
        title = _clean_str(payload.get("title"), 255)
        if not title:
            return Response(
                {"success": False, "message": "Section title is required.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        raw_order = payload.get("sortOrder")
        section = DigiClassSection.objects.create(
            key=_unique_section_key(title),
            title=title,
            subtitle=_clean_str(payload.get("subtitle")),
            sort_order=(
                _safe_int(raw_order)
                if raw_order not in (None, "")
                else _next_sort_order(DigiClassSection)
            ),
            is_active=payload.get("isActive", True) is not False,
        )
        bump()
        return ok(digi_section_data(section), message="Section created", status=201)


class DigiSectionDetailView(EnvelopeMixin, APIView):
    permission_classes = [IsWebsiteCmsUser]

    def patch(self, request, pk):
        section = get_object_or_404(DigiClassSection, pk=pk)
        payload = request.data or {}
        if "title" in payload:
            title = _clean_str(payload["title"], 255)
            if not title:
                return Response(
                    {"success": False, "message": "Section title is required.", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
            section.title = title
        if "subtitle" in payload:
            section.subtitle = _clean_str(payload["subtitle"])
        if "sortOrder" in payload:
            section.sort_order = int(payload["sortOrder"] or 0)
        if "isActive" in payload:
            section.is_active = payload["isActive"] is not False
        section.save()
        bump()
        return ok(digi_section_data(section), message="Section updated")

    def delete(self, request, pk):
        section = get_object_or_404(DigiClassSection, pk=pk)
        used = DigiClassItem.objects.filter(group=section.key).count()
        if used:
            return Response(
                {
                    "success": False,
                    "message": f"Move or delete the {used} item(s) in this section first.",
                    "errors": {},
                },
                status=HTTP_400_BAD_REQUEST,
            )
        section.delete()
        bump()
        return ok(None, message="Section deleted")


class AlbumView(EnvelopeMixin, APIView):
    permission_classes = [IsWebsiteCmsUser]

    def get(self, request):
        if request.query_params.get("home"):
            data = []
            for album in GalleryAlbum.objects.filter(is_active=True):
                data.append(album_data(album, images=list(album.images.all())))
            return ok(data, message="Albums retrieved")
        data = []
        for album in GalleryAlbum.objects.all():
            item = album_data(album, images=list(album.images.all()) if request.query_params.get("expand") else [])
            item["imageCount"] = album.images.count()
            data.append(item)
        return ok(data, message="Albums retrieved")


class AlbumWriteView(EnvelopeMixin, APIView):
    permission_classes = [IsWebsiteCmsUser]

    def _validate_title_slug(self, payload, instance=None):
        title = _clean_str(payload.get("title"), 255)
        if instance and "title" not in payload:
            title = instance.title
        if not title:
            return None, None, ("Title is required.",)
        slug_src = _clean_str(payload.get("slug"), 255)
        if not slug_src and "title" in payload and not instance:
            slug_src = title
        if slug_src is not None and str(slug_src).strip() != "":
            try:
                slug = validate_slug(slug_src)
            except ValueError as exc:
                return None, None, (str(exc),)
        else:
            slug = getattr(instance, "slug", None)
        if not slug:
            slug = validate_slug(_clean_str(title, 255))
        clash = GalleryAlbum.objects.filter(slug=slug)
        if instance:
            clash = clash.exclude(pk=instance.pk)
        if clash.exists():
            return None, None, ("An album with this slug already exists.",)
        return title, slug, None

    def post(self, request):
        payload = request.data or {}
        title, slug, failure = self._validate_title_slug(payload)
        if failure:
            return Response(
                {"success": False, "message": failure[0], "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        album = GalleryAlbum.objects.create(
            title=title,
            slug=slug,
            description=_clean_str(payload.get("description")),
            cover=_clean_str(payload.get("cover"), 255),
            is_active=payload.get("isActive", True) is not False,
            sort_order=int(payload.get("sortOrder") or 0),
        )
        bump()
        return ok(album_data(album), message="Album created", status=201)

    def patch(self, request, pk):
        album = get_object_or_404(GalleryAlbum, pk=pk)
        payload = request.data or {}
        title, slug, failure = self._validate_title_slug(payload, album)
        if failure:
            return Response(
                {"success": False, "message": failure[0], "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        album.title = title
        album.slug = slug
        if "description" in payload:
            album.description = _clean_str(payload["description"])
        if "isActive" in payload:
            album.is_active = payload["isActive"] is not False
        if "sortOrder" in payload:
            album.sort_order = int(payload["sortOrder"] or 0)
        old = album.cover
        if "cover" in payload:
            album.cover = _clean_str(payload["cover"], 255)
        album.save()
        if old and old != album.cover:
            delete_photo(old)
        bump()
        return ok(album_data(album), message="Album updated")

    def delete(self, request, pk):
        album = get_object_or_404(GalleryAlbum, pk=pk)
        for image in album.images.all():
            delete_photo(image.image)
        if album.cover:
            delete_photo(album.cover)
        album.delete()
        bump()
        return ok(None, message="Album deleted")


class GalleryImageUploadView(EnvelopeMixin, APIView):
    """POST /website/albums/<id>/images — one or many images per request."""

    permission_classes = [IsWebsiteCmsUser]

    def post(self, request, album_id):
        album = get_object_or_404(GalleryAlbum, pk=album_id)
        files = request.FILES.getlist("images") or ([request.FILES["image"]] if "image" in request.FILES else [])
        if not files:
            return Response(
                {"success": False, "message": "No image uploaded.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        captions = request.data.get("captions") or []
        if isinstance(captions, str):
            captions = [captions]
        created = []
        errors = []
        next_order = album.images.aggregate(max=db_models.Max("sort_order"))["max"] or 0
        for index, uploaded in enumerate(files):
            try:
                path = save_image(uploaded, "gallery", album.title)
            except ValueError as exc:
                errors.append(f"{getattr(uploaded, 'name', 'file')}: {exc}")
                continue
            next_order += 1
            created.append(
                GalleryImage.objects.create(
                    album=album,
                    image=path,
                    caption=_clean_str(captions[index] if index < len(captions) else "", 255),
                    sort_order=next_order,
                )
            )
        payload = album_data(album, images=list(album.images.all()))
        payload["errors"] = errors
        bump()
        return ok(payload, message=f"{len(created)} image(s) uploaded", status=201)


class GalleryImageDetailView(EnvelopeMixin, APIView):
    """PATCH (caption/order) and DELETE a single gallery image."""

    permission_classes = [IsWebsiteCmsUser]

    def patch(self, request, album_id, img_id):
        image = get_object_or_404(GalleryImage, pk=img_id, album_id=album_id)
        payload = request.data or {}
        if "caption" in payload:
            image.caption = _clean_str(payload["caption"], 255)
        if "sortOrder" in payload:
            image.sort_order = int(payload["sortOrder"] or 0)
        image.save()
        bump()
        return ok(album_data(image.album, images=list(image.album.images.all())), message="Image updated")

    def delete(self, request, album_id, img_id):
        image = get_object_or_404(GalleryImage, pk=img_id, album_id=album_id)
        delete_photo(image.image)
        album = image.album
        # A deleted cover falls back to the first remaining image.
        cover_was = album.cover
        image.delete()
        if cover_was and not album.images.filter(image=cover_was).exists():
            first = album.images.order_by("sort_order", "id").first()
            album.cover = first.image if first else ""
            album.save(update_fields=["cover", "updated_at"])
        bump()
        return ok(album_data(album, images=list(album.images.all())), message="Image deleted")


class ContactInfoView(EnvelopeMixin, APIView):
    permission_classes = [IsWebsiteCmsUser]

    def get(self, request):
        return ok(contact_info_data(ContactInfo.objects.filter(pk=1).first()), message="Contact info retrieved")

    def put(self, request):
        info = ContactInfo.objects.filter(pk=1).first() or ContactInfo(pk=1)
        payload = request.data or {}
        if "address" in payload:
            info.address = _clean_str(payload["address"], 512)
        if "phones" in payload:
            info.phones = _clean_list(payload["phones"], item_limit=64)
        if "email" in payload:
            info.email = _clean_str(payload["email"], 254)
        if "officeHours" in payload:
            info.office_hours = _clean_str(payload["officeHours"], 255)
        if "mapEmbed" in payload:
            info.map_embed = _clean_str(payload["mapEmbed"])
        if "mapUrl" in payload:
            info.map_url = _clean_str(payload["mapUrl"], 255)
        info.save()
        bump()
        return ok(contact_info_data(info), message="Contact info updated")


class InboxView(EnvelopeMixin, APIView):
    """Paginated contact-message inbox (?status=new|read|replied)."""

    permission_classes = [IsWebsiteCmsUser]
    pagination_class = None

    def get(self, request):
        rows = ContactMessage.objects.all()
        status_value = request.query_params.get("status")
        if status_value:
            valid = {choice.value for choice in ContactMessage.Status}
            if status_value not in valid:
                return Response(
                    {"success": False, "message": "Unknown status filter.", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
            rows = rows.filter(status=status_value)
        return ok(
            [contact_message_data(r) for r in rows], message="Inbox retrieved"
        )


class InboxDetailView(EnvelopeMixin, APIView):
    permission_classes = [IsWebsiteCmsUser]

    def patch(self, request, pk):
        row = get_object_or_404(ContactMessage, pk=pk)
        status_value = request.data.get("status")
        if status_value:
            valid = {choice.value for choice in ContactMessage.Status}
            if status_value not in valid:
                return Response(
                    {"success": False, "message": "Unknown status.", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
            row.status = status_value
            row.save(update_fields=["status", "updated_at"])
        return ok(contact_message_data(row), message="Message updated")

    def delete(self, request, pk):
        get_object_or_404(ContactMessage, pk=pk).delete()
        return ok(None, message="Message deleted")


class EmailSettingsView(EnvelopeMixin, APIView):
    """GET/PUT /website/email — SMTP settings. Password is write-only.

    A blank password on PUT keeps the stored one; a non-blank value is
    encrypted and replaces it. The API never returns the password.
    """

    permission_classes = [IsSuperAdmin]

    def get(self, request):
        cfg = WebsiteEmailSettings.objects.filter(pk=1).first() or WebsiteEmailSettings(pk=1)
        return ok(email_settings_data(cfg), message="Email settings retrieved")

    def put(self, request):
        cfg = WebsiteEmailSettings.objects.filter(pk=1).first() or WebsiteEmailSettings(pk=1)
        payload = request.data or {}
        if "host" in payload:
            cfg.host = _clean_str(payload["host"], 255)
        if "port" in payload:
            try:
                cfg.port = max(1, min(int(payload["port"]), 65535))
            except (TypeError, ValueError):
                pass
        if "username" in payload:
            cfg.username = _clean_str(payload["username"], 255)
        password = str(payload.get("password") or "")
        if password.strip():
            cfg.password = encrypt(password.strip())
        if "useTls" in payload:
            cfg.use_tls = bool(payload["useTls"])
        if "useSsl" in payload:
            cfg.use_ssl = bool(payload["useSsl"])
        if cfg.use_ssl and cfg.use_tls:
            # Mutually exclusive transports — 465 (implicit SSL) vs 587 (STARTTLS).
            cfg.use_tls = False
        if "fromName" in payload:
            cfg.from_name = _clean_str(payload["fromName"], 255)
        if "fromEmail" in payload:
            cfg.from_email = _clean_str(payload["fromEmail"], 254)
        if "toEmail" in payload:
            cfg.to_email = _clean_str(payload["toEmail"], 254)
        if "replyTo" in payload:
            cfg.reply_to = _clean_str(payload["replyTo"], 254)
        cfg.save()
        return ok(email_settings_data(cfg), message="Email settings updated")


class EmailTestView(EnvelopeMixin, APIView):
    """POST /website/email/test — send a test email, return the real error."""

    permission_classes = [IsSuperAdmin]

    def post(self, request):
        cfg = WebsiteEmailSettings.objects.filter(pk=1).first()
        to_email = _clean_str((request.data or {}).get("toEmail"), 254) or None
        sent, error = send_test_email(cfg, to_email)
        return ok(
            {"sent": sent, "error": error},
            message="Test email sent" if sent else "Test email failed",
        )


class PagesView(EnvelopeMixin, APIView):
    permission_classes = [IsSuperAdmin]

    def get(self, request):
        return ok(
            [custom_page_data(p) for p in CustomPage.objects.all()],
            message="Pages retrieved",
        )

    def post(self, request):
        payload = request.data or {}
        title = _clean_str(payload.get("title"), 255)
        if not title:
            return Response(
                {"success": False, "message": "Title is required.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        try:
            slug = validate_slug(payload.get("slug") or title)
        except ValueError as exc:
            return Response(
                {"success": False, "message": str(exc), "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        if CustomPage.objects.filter(slug=slug).exists():
            return Response(
                {"success": False, "message": "A page with this slug already exists.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        page = CustomPage.objects.create(
            slug=slug,
            title=title,
            hero_image=_clean_str(payload.get("heroImage"), 255),
            body=_clean_str(payload.get("body")),
            is_published=payload.get("isPublished", True) is not False,
            show_in_nav=payload.get("showInNav", True) is not False,
            sort_order=int(payload.get("sortOrder") or 0),
            meta_title=_clean_str(payload.get("metaTitle"), 255),
            meta_description=_clean_str(payload.get("metaDescription"), 500),
        )
        bump()
        return ok(custom_page_data(page), message="Page created", status=201)


class PageDetailView(EnvelopeMixin, APIView):
    permission_classes = [IsSuperAdmin]

    def get(self, request, pk):
        page = get_object_or_404(CustomPage, pk=pk)
        return ok(custom_page_data(page), message="Page retrieved")

    def patch(self, request, pk):
        page = get_object_or_404(CustomPage, pk=pk)
        payload = request.data or {}
        if "slug" in payload:
            try:
                slug = validate_slug(payload["slug"])
            except ValueError as exc:
                return Response(
                    {"success": False, "message": str(exc), "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
            clash = CustomPage.objects.filter(slug=slug).exclude(pk=pk).exists()
            if clash:
                return Response(
                    {"success": False, "message": "A page with this slug already exists.", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
            page.slug = slug
        if "title" in payload and not _clean_str(payload["title"]):
            return Response(
                {"success": False, "message": "Title is required.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        for key, attr in (
            ("title", "title"), ("body", "body"), ("metaTitle", "meta_title"),
            ("metaDescription", "meta_description"),
        ):
            if key in payload:
                setattr(page, attr, _clean_str(payload[key]))
        if "isPublished" in payload:
            page.is_published = payload["isPublished"] is not False
        if "showInNav" in payload:
            page.show_in_nav = payload["showInNav"] is not False
        if "sortOrder" in payload:
            page.sort_order = int(payload["sortOrder"] or 0)
        old = page.hero_image
        if "heroImage" in payload:
            page.hero_image = _clean_str(payload["heroImage"], 255)
        page.save()
        if old and old != page.hero_image:
            delete_photo(old)
        bump()
        return ok(custom_page_data(page), message="Page updated")

    def delete(self, request, pk):
        page = get_object_or_404(CustomPage, pk=pk)
        if page.hero_image:
            delete_photo(page.hero_image)
        page.delete()
        bump()
        return ok(None, message="Page deleted")


class WebsiteUploadView(EnvelopeMixin, APIView):
    """POST /website/upload — a website/branding image; returns the paths.

    The client uploads here first, then stores the returned ``path`` on the
    content field it is editing (separates upload from "save form").
    """

    permission_classes = [IsWebsiteCmsUser]

    kind_map = {"website": "website", "gallery": "gallery", "branding": "branding"}

    def post(self, request):
        uploaded = request.FILES.get("file") or request.FILES.get("image")
        if uploaded is None:
            return Response(
                {"success": False, "message": "No image uploaded.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        kind = self.kind_map.get(str(request.data.get("kind") or "website"))
        try:
            path = save_image(uploaded, kind, request.data.get("name") or uploaded.name)
        except ValueError as exc:
            return Response(
                {"success": False, "message": str(exc), "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        return ok({"path": path, "url": photo_url(path)}, message="Image uploaded", status=201)


class WebsiteUploadFileView(EnvelopeMixin, APIView):
    """POST /website/upload/file — admission brochure (PDF only)."""

    permission_classes = [IsWebsiteCmsUser]

    def post(self, request):
        uploaded = request.FILES.get("file")
        if uploaded is None:
            return Response(
                {"success": False, "message": "No file uploaded.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        try:
            path = save_brochure(uploaded, request.data.get("name") or uploaded.name)
        except ValueError as exc:
            return Response(
                {"success": False, "message": str(exc), "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        return ok({"path": path, "url": photo_url(path)}, message="File uploaded", status=201)
