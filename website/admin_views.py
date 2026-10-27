"""Super-admin content management for the public website.

Every endpoint here is ``IsSuperAdmin``-only and sits behind the
authentication machinery, unlike the public views. Writes bump
``WebsiteConfig.content_version`` which drives the public ETag.
"""

from datetime import datetime

from django.db import models as db_models
from django.shortcuts import get_object_or_404
from rest_framework.response import Response
from rest_framework.status import HTTP_400_BAD_REQUEST, HTTP_404_NOT_FOUND
from rest_framework.views import APIView

from accounts.permissions import IsSuperAdmin
from core.api import EnvelopeMixin, ok, as_date_iso
from core.photos import photo_url, delete_photo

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
    GalleryImage,
    HeroSlide,
    HomeContent,
    SiteMessage,
    SiteStat,
    WebsiteConfig,
    WebsiteEmailSettings,
)
from .crypto import encrypt, decrypt
from .mailer import send_contact_email, send_test_email
from .serializers import (
    _clean_list,
    _clean_steps,
    _clean_str,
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
    email_settings_data,
    home_data,
    message_data,
    slide_data,
    stat_data,
    validate_slug,
)
from .serializers import (
    _sanitise_map_embed,
)
from .uploads import save_brochure, save_image


def _config():
    return WebsiteConfig.objects.filter(pk=1).first() or WebsiteConfig(pk=1)


def bump():
    """Content changed → bump the payload version so ETags rotate."""
    cfg = WebsiteConfig.objects.filter(pk=1).first()
    if cfg:
        cfg.content_version = (cfg.content_version or 0) + 1
        cfg.save(update_fields=["content_version", "updated_at"])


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
        for key, attr in (("logo", "logo"), ("favicon", "favicon"), ("ogImage", "og_image")):
            if key in payload:
                path = _clean_str(payload[key], 255)
                old = getattr(cfg, attr)
                setattr(cfg, attr, path)
                changed = True
                if old and old != path:
                    delete_photo(old)
        if "themeKey" in payload:
            theme = _clean_str(payload["themeKey"], 32)
            if theme not in ("classic", "modern"):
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
            known = {i["key"] for i in (
                {"key": "digi-class"}, {"key": "home"}, {"key": "about"},
                {"key": "messages"}, {"key": "admission"}, {"key": "gallery"},
                {"key": "contact"},
            )}
            cfg.hidden_nav_keys = [k for k in keys if k in known]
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
            image=_clean_str(payload.get("image"), 255),
            title=title,
            subtitle=_clean_str(payload.get("subtitle"), 512),
            cta_label=_clean_str(payload.get("ctaLabel"), 64),
            cta_url=_clean_str(payload.get("ctaUrl"), 255),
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
            "title": "title", "subtitle": "subtitle", "ctaLabel": "cta_label",
            "ctaUrl": "cta_url", "sortOrder": "sort_order",
        }
        for key, attr in mapping.items():
            if key in payload:
                setattr(slide, attr, payload[key])
        old = slide.image
        if "image" in payload:
            slide.image = _clean_str(payload["image"], 255)
        if "isActive" in payload:
            slide.is_active = payload["isActive"] is not False
        slide.save()
        if "image" in payload and old and old != slide.image:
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


class HomeContentView(EnvelopeMixin, APIView):
    permission_classes = [IsSuperAdmin]

    def get(self, request):
        return ok(home_data(HomeContent.objects.filter(pk=1).first()), message="Home content retrieved")

    def put(self, request):
        home = HomeContent.objects.filter(pk=1).first() or HomeContent(pk=1)
        payload = request.data or {}
        mapping = {
            "aboutEyebrow": "about_eyebrow",
            "aboutHeading": "about_heading",
            "aboutBody": "about_body",
            "aboutCtaLabel": "about_cta_label",
            "messageTeaserHeading": "message_teaser_heading",
            "galleryHeading": "gallery_heading",
            "ctaHeading": "cta_heading",
            "ctaBody": "cta_body",
            "ctaLabel": "cta_label",
            "ctaUrl": "cta_url",
            "campusHeading": "campus_heading",
            "campusBody": "campus_body",
        }
        for key, attr in mapping.items():
            if key in payload:
                setattr(home, attr, _clean_str(payload[key]))
        if "galleryLimit" in payload:
            try:
                home.gallery_limit = max(1, min(int(payload["galleryLimit"]), 24))
            except (TypeError, ValueError):
                pass
        if "aboutImage" in payload:
            self._replace(home, "about_image", payload["aboutImage"])
        if "ctaImage" in payload:
            self._replace(home, "cta_image", payload["ctaImage"])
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
    permission_classes = [IsSuperAdmin]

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
            image=_clean_str(payload.get("image"), 255),
            map_url=_clean_str(payload.get("mapUrl"), 255),
            facilities=_clean_list(payload.get("facilities")),
            is_main=payload.get("isMain") is True,
            is_active=payload.get("isActive", True) is not False,
            sort_order=int(payload.get("sortOrder") or 0),
        )
        bump()
        return ok(campus_data(campus), message="Campus created", status=201)


class CampusDetailView(EnvelopeMixin, APIView):
    permission_classes = [IsSuperAdmin]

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
        old = campus.image
        if "image" in payload:
            campus.image = _clean_str(payload["image"], 255)
        campus.save()
        if "image" in payload and old and old != campus.image:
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


class AboutContentView(EnvelopeMixin, APIView):
    permission_classes = [IsSuperAdmin]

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
        # Values may be [{title, body}] strings — normalised to the dict shape.
        if "values" in payload:
            raw = payload["values"]
            if isinstance(raw, list):
                values = []
                for value in raw[:20]:
                    if isinstance(value, dict):
                        title = _clean_str(value.get("title"), 255)
                        body = _clean_str(value.get("body"), 2000)
                        if title:
                            values.append({"title": title, "body": body})
                    elif isinstance(value, str) and value.strip():
                        values.append({"title": value.strip()[:255], "body": ""})
                about.values = values
        old = about.image
        if "image" in payload:
            about.image = _clean_str(payload["image"], 255)
        about.save()
        if "image" in payload and old and old != about.image:
            delete_photo(old)
        bump()
        return ok(about_data(about), message="About content updated")


class MessagesView(EnvelopeMixin, APIView):
    """Chairperson + Principal message rows (the fixed /messages page)."""

    permission_classes = [IsSuperAdmin]

    def get(self, request):
        rows = SiteMessage.objects.all() if request.query_params.get("all") else SiteMessage.objects.filter(is_active=True)
        return ok([message_data(m) for m in rows], message="Messages retrieved")

    def post(self, request):
        payload = request.data or {}
        role = str(payload.get("role") or "")
        if role not in (SiteMessage.Role.CHAIRPERSON, SiteMessage.Role.PRINCIPAL):
            return Response(
                {"success": False, "message": "Role must be chairperson or principal.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        name = _clean_str(payload.get("name"), 255)
        body = _clean_str(payload.get("body"))
        if not name or not body:
            return Response(
                {"success": False, "message": "Name and message body are required.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        # One row per role: re-upsert that role's row so the /messages page
        # can never grow duplicate chairpersons.
        row = SiteMessage.objects.filter(role=role).first() or SiteMessage(role=role)
        row.name = name
        row.designation = _clean_str(payload.get("designation"), 255)
        old = row.photo
        row.photo = _clean_str(payload.get("photo"), 255)
        row.body = _clean_str(payload.get("body"))
        row.is_active = payload.get("isActive", True) is not False
        row.sort_order = 0 if role == SiteMessage.Role.CHAIRPERSON else 1
        row.save()
        if old and old != row.photo:
            delete_photo(old)
        bump()
        return ok(message_data(row), message="Message saved", status=201)


class MessageDetailView(EnvelopeMixin, APIView):
    permission_classes = [IsSuperAdmin]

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


class AdmissionContentView(EnvelopeMixin, APIView):
    permission_classes = [IsSuperAdmin]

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
    permission_classes = [IsSuperAdmin]

    def get(self, request):
        items = (
            DigiClassItem.objects.filter(is_active=True)
            if not request.query_params.get("all")
            else DigiClassItem.objects.all()
        )
        content = DigiClassContent.objects.filter(pk=1).first()
        payload = digi_class_data(content, items=[digi_item_data(i) for i in items])
        return ok(payload, message="DigiClass content retrieved")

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
        return ok(digi_class_data(content), message="DigiClass content updated")


class DigiItemView(EnvelopeMixin, APIView):
    permission_classes = [IsSuperAdmin]

    def get(self, request):
        items = DigiClassItem.objects.all()
        return ok(
            [digi_item_data(i) for i in items], message="DigiClass items retrieved"
        )

    def post(self, request):
        payload = request.data or {}
        title = _clean_str(payload.get("title"), 255)
        if not title:
            return Response(
                {"success": False, "message": "Title is required.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        item = DigiClassItem.objects.create(
            title=title,
            description=_clean_str(payload.get("description")),
            image=_clean_str(payload.get("image"), 255),
            link=_clean_str(payload.get("link"), 255),
            category=_clean_str(payload.get("category"), 64),
            is_active=payload.get("isActive", True) is not False,
            sort_order=int(payload.get("sortOrder") or 0),
        )
        bump()
        data = digi_class_data(DigiClassContent.objects.filter(pk=1).first())
        return ok(data, message="Item created", status=201)


class DigiItemDetailView(EnvelopeMixin, APIView):
    permission_classes = [IsSuperAdmin]

    def patch(self, request, pk):
        item = get_object_or_404(DigiClassItem, pk=pk)
        payload = request.data or {}
        for key, attr in (
            ("title", "title"), ("description", "description"), ("link", "link"),
            ("category", "category"), ("sortOrder", "sort_order"),
        ):
            if key in payload:
                setattr(item, attr, _clean_str(payload[key]) if attr != "sort_order" else payload[key])
        if "isActive" in payload:
            item.is_active = payload["isActive"] is not False
        old = item.image
        if "image" in payload:
            item.image = _clean_str(payload["image"], 255)
        item.save()
        if old and old != item.image:
            delete_photo(old)
        bump()
        return ok(digi_item_data(item), message="Item updated")

    def delete(self, request, pk):
        item = get_object_or_404(DigiClassItem, pk=pk)
        if item.image:
            delete_photo(item.image)
        item.delete()
        bump()
        return ok(None, message="Item deleted")


class AlbumView(EnvelopeMixin, APIView):
    permission_classes = [IsSuperAdmin]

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
    permission_classes = [IsSuperAdmin]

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

    permission_classes = [IsSuperAdmin]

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

    permission_classes = [IsSuperAdmin]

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
    permission_classes = [IsSuperAdmin]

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

    permission_classes = [IsSuperAdmin]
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
    permission_classes = [IsSuperAdmin]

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

    permission_classes = [IsSuperAdmin]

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

    permission_classes = [IsSuperAdmin]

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
