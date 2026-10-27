"""Website serializers: camelCase shapes for the Vue frontend.

Hand-built dicts following the project convention (see core.frontend_views).
File paths are relative on the record; URLs are exposed as ``/media/<path>``.
"""

import re

from core.api import as_date_iso, as_datetime_iso
from core.photos import photo_url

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
)

_SLUG_RE = re.compile(r"^[a-z0-9-]+$")

# Slugs a custom page can never take: they are routes of the app/panel
# itself, plus the seven fixed site pages. Blocked at creation and edit.
RESERVED_SLUGS = {
    "admin", "login", "logout", "super-admin", "parent", "teacher", "live",
    "api", "media", "static", "access-denied", "module-unavailable",
    "suspended", "about", "messages", "admission", "digi-class", "gallery",
    "contact", "home",
}


def validate_slug(slug):
    """Normalise + validate a custom-page slug. Returns slug or raises ValueError."""
    slug = str(slug or "").strip().lower()
    if not _SLUG_RE.match(slug):
        raise ValueError("Slug may only contain lowercase letters, numbers and dashes.")
    if len(slug) < 1 or len(slug) > 120:
        raise ValueError("Slug must be 1–120 characters.")
    if slug in RESERVED_SLUGS:
        raise ValueError(f"The slug '{slug}' is reserved.")
    return slug


def config_data(config):
    from core.models import SystemConfig

    school = SystemConfig.objects.filter(pk=1).first()
    school_name = getattr(school, "platform_name", "") if school else ""
    return {
        "siteTitle": config.site_title or school_name,
        "tagline": config.tagline,
        "themeKey": config.theme_key,
        "logoUrl": photo_url(config.logo),
        "faviconUrl": photo_url(config.favicon),
        # Management-only raw paths (the public payload ignores these).
        "logoPath": config.logo,
        "faviconPath": config.favicon,
        "ogImagePath": config.og_image,
        "isPublished": config.is_published,
        # Top-level edit keys (public readers use ``socials``).
        "facebook": config.facebook_url,
        "youtube": config.youtube_url,
        "instagram": config.instagram_url,
        "whatsapp": config.whatsapp_number,
        "primaryColor": config.primary_color,
        "secondaryColor": config.secondary_color,
        "footerText": config.footer_text,
        "socials": {
            "facebook": config.facebook_url,
            "youtube": config.youtube_url,
            "instagram": config.instagram_url,
            "whatsapp": config.whatsapp_number,
        },
        "seo": {
            "title": config.meta_title or (config.site_title or school_name),
            "description": config.meta_description,
            "ogImageUrl": photo_url(config.og_image),
        },
        "hiddenNavKeys": list(config.hidden_nav_keys or []),
        "contentVersion": config.content_version,
    }


def slide_data(slide):
    return {
        "id": slide.pk,
        "imagePath": slide.image,
        "imageUrl": photo_url(slide.image),
        "title": slide.title,
        "subtitle": slide.subtitle,
        "ctaLabel": slide.cta_label,
        "ctaUrl": slide.cta_url,
        "isActive": slide.is_active,
        "sortOrder": slide.sort_order,
    }


def stat_data(stat):
    return {
        "id": stat.pk,
        "label": stat.label,
        "value": stat.value,
        "icon": stat.icon,
        "isActive": stat.is_active,
        "sortOrder": stat.sort_order,
    }


def home_data(home):
    if home is None:
        home = HomeContent(pk=1)
    return {
        "aboutEyebrow": home.about_eyebrow,
        "aboutHeading": home.about_heading,
        "aboutBody": home.about_body,
        "aboutImagePath": home.about_image,
        "aboutImageUrl": photo_url(home.about_image),
        "aboutCtaLabel": home.about_cta_label,
        "messageTeaserHeading": home.message_teaser_heading,
        "galleryHeading": home.gallery_heading,
        "galleryLimit": home.gallery_limit,
        "ctaHeading": home.cta_heading,
        "ctaBody": home.cta_body,
        "ctaLabel": home.cta_label,
        "ctaUrl": home.cta_url,
        "ctaImagePath": home.cta_image,
        "ctaImageUrl": photo_url(home.cta_image),
        "campusHeading": home.campus_heading,
        "campusBody": home.campus_body,
    }


def campus_data(campus):
    return {
        "id": campus.pk,
        "name": campus.name,
        "address": campus.address,
        "phone": campus.phone,
        "email": campus.email,
        "imageUrl": photo_url(campus.image),
        "imagePath": campus.image,
        "mapUrl": campus.map_url,
        "facilities": list(campus.facilities or []),
        "isMain": campus.is_main,
        "isActive": campus.is_active,
        "sortOrder": campus.sort_order,
    }


def about_data(about):
    if about is None:
        about = AboutContent(pk=1)
    return {
        "eyebrow": about.eyebrow,
        "heading": about.heading,
        "intro": about.intro,
        "history": about.history,
        "mission": about.mission,
        "vision": about.vision,
        "values": list(about.values or []),
        "establishedYear": about.established_year,
        "imagePath": about.image,
        "imageUrl": photo_url(about.image),
    }


def message_data(message):
    return {
        "id": message.pk,
        "role": message.role,
        "name": message.name,
        "designation": message.designation,
        "photoPath": message.photo,
        "photoUrl": photo_url(message.photo),
        "body": message.body,
        "isActive": message.is_active,
        "sortOrder": message.sort_order,
    }


def admission_data(admission):
    if admission is None:
        admission = AdmissionContent(pk=1)
    return {
        "heading": admission.heading,
        "intro": admission.intro,
        "requirements": list(admission.requirements or []),
        "steps": list(admission.steps or []),
        "feeNote": admission.fee_note,
        "deadline": as_date_iso(admission.deadline),
        "applyUrl": admission.apply_url,
        "brochurePath": admission.brochure,
        "brochureUrl": f"/media/{admission.brochure}" if admission.brochure else "",
        "imagePath": admission.image,
        "imageUrl": photo_url(admission.image),
    }


def digi_class_data(content, items=None):
    if content is None:
        content = DigiClassContent(pk=1)
    payload = {
        "heading": content.heading,
        "intro": content.intro,
        "body": content.body,
        "imagePath": content.image,
        "imageUrl": photo_url(content.image),
        "videoUrl": content.video_url,
        # Accept raw rows or pre-serialized dicts (some callers pre-serialize);
        # feeding dicts back through digi_item_data used to crash with a 500.
        "items": [
            item if isinstance(item, dict) else digi_item_data(item)
            for item in (items if items is not None else [])
        ],
    }
    return payload


def digi_item_data(item):
    return {
        "id": item.pk,
        "title": item.title,
        "description": item.description,
        "imagePath": item.image,
        "imageUrl": photo_url(item.image),
        "link": item.link,
        "category": item.category,
        "isActive": item.is_active,
        "sortOrder": item.sort_order,
    }


def album_data(album, images=None):
    data = {
        "id": album.pk,
        "slug": album.slug,
        "title": album.title,
        "description": album.description,
        "coverPath": album.cover,
        "coverUrl": photo_url(album.cover),
        "isActive": album.is_active,
        "sortOrder": album.sort_order,
        "images": [gallery_image_data(i) for i in (images if images is not None else [])],
    }
    return data


def gallery_image_data(image):
    return {
        "id": image.pk,
        "imageUrl": photo_url(image.image),
        "caption": image.caption,
        "sortOrder": image.sort_order,
    }


def contact_info_data(info):
    if info is None:
        info = ContactInfo(pk=1)
    return {
        "address": info.address,
        "phones": list(info.phones or []),
        "email": info.email,
        "officeHours": info.office_hours,
        "mapEmbed": _sanitise_map_embed(info.map_embed),
        "mapUrl": info.map_url,
    }


_SCRIPT_RE = re.compile(r"<\s*script", re.IGNORECASE)


def _sanitise_map_embed(value):
    """Map embeds are the only near-HTML field; strip anything dangerous."""
    text = str(value or "").strip()
    if not text:
        return ""
    if _SCRIPT_RE.search(text) or "onerror" in text.lower() or "javascript:" in text.lower():
        return ""
    # A bare <iframe src> is the expected input; anything much longer than
    # that gets dropped in favour of map_url.
    if len(text) > 500 and "<" not in text[:1]:
        return ""
    return text


def contact_message_data(row):
    return {
        "id": row.pk,
        "name": row.name,
        "email": row.email,
        "phone": row.phone,
        "subject": row.subject,
        "body": row.body,
        "status": row.status,
        "emailSent": row.email_sent,
        "emailError": row.email_error,
        "createdAt": as_datetime_iso(row.created_at),
    }


def custom_page_data(page):
    return {
        "id": page.pk,
        "slug": page.slug,
        "title": page.title,
        "heroImagePath": page.hero_image,
        "heroImageUrl": photo_url(page.hero_image),
        "body": page.body,
        "isPublished": page.is_published,
        "showInNav": page.show_in_nav,
        "sortOrder": page.sort_order,
        "metaTitle": page.meta_title,
        "metaDescription": page.meta_description,
    }


def email_settings_data(cfg):
    """Password is never serialised — only whether one exists."""
    return {
        "host": cfg.host,
        "port": cfg.port,
        "username": cfg.username,
        "passwordSet": bool(cfg.password),
        "useTls": cfg.use_tls,
        "useSsl": cfg.use_ssl,
        "fromName": cfg.from_name,
        "fromEmail": cfg.from_email,
        "toEmail": cfg.to_email,
        "replyTo": cfg.reply_to,
    }


def _clean_str(value, limit=None):
    text = str(value if value is not None else "")
    if limit is not None:
        text = text[:limit]
    return text.strip()


def _clean_list(value, item_limit=255, max_items=100):
    """String list from a JSON payload (requirements, facilities, phones)."""
    if not isinstance(value, list):
        return []
    clean = []
    for raw in value[:max_items]:
        if isinstance(raw, str) and raw.strip():
            clean.append(raw.strip()[:item_limit])
    return clean


def _clean_steps(value, max_items=30):
    """[{"title","body"}] from a JSON payload; junk entries are dropped."""
    if not isinstance(value, list):
        return []
    clean = []
    for raw in value[:max_items]:
        if not isinstance(raw, dict):
            continue
        title = _clean_str(raw.get("title"), 255)
        body = _clean_str(raw.get("body"), 2000)
        if title:
            clean.append({"title": title, "body": body})
    return clean
