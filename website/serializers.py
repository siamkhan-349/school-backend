"""Website serializers: camelCase shapes for the Vue frontend.

Hand-built dicts following the project convention (see core.frontend_views).
File paths are relative on the record; URLs are exposed as ``/media/<path>``.
"""

import re
from urllib.parse import quote_plus

from core.api import as_date_iso, as_datetime_iso
from core.photos import photo_url
from core.schooltime import local_today

from .constants import FIXED_NAV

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
    GalleryAlbum,
    GalleryImage,
    HeroSlide,
    HomeContent,
    SiteFaq,
    SiteFeature,
    SiteMessage,
    SiteNotice,
    SiteStat,
    SiteTestimonial,
    Trustee,
    WebsiteConfig,
)

_SLUG_RE = re.compile(r"^[a-z0-9-]+$")

# Public home-page block order. Hero is always first and is never reordered;
# the super admin drags the rest. Missing keys are appended in this order.
HOME_SECTION_KEYS = (
    "hero",
    "admission",
    "stats",
    "about",
    "features",
    "noticeBoard",
    "messages",
    "campuses",
    "maps",
    "gallery",
    "testimonials",
    "faq",
    "cta",
)

# Slugs a custom page can never take: they are routes of the app/panel
# itself, plus the seven fixed site pages. Blocked at creation and edit.
RESERVED_SLUGS = {
    "admin", "login", "logout", "super-admin", "parent", "teacher", "live",
    "api", "media", "static", "access-denied", "module-unavailable",
    "suspended", "about", "messages", "managing-committee", "board-of-trustees",
    "trustees", "trustee",  # legacy/alternate Board of Trustees URLs
    "admission", "digital-class",
    "digi-class",  # legacy URL of the Digital Class page (redirects)
    "gallery", "contact", "home", "notices",
}

# Footer columns the super admin can switch on/off from the Footer tab.
# Missing keys mean True everywhere, so a blank/absent map shows all columns.
FOOTER_SECTION_KEYS = ("quickLinks", "campuses", "contact", "socials")


def footer_sections_data(config):
    """Footer column visibility with True defaults for any missing key."""
    stored = config.footer_sections if isinstance(config.footer_sections, dict) else {}
    return {key: stored.get(key, True) is not False for key in FOOTER_SECTION_KEYS}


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
    # The footer renders the shared navbar logo unless the super admin opted
    # into footer-only images; resolve the effective pair once here.
    use_separate_footer_logo = bool(config.use_separate_footer_logo)
    footer_logo_effective = config.footer_logo if use_separate_footer_logo else config.logo
    footer_logo_full_effective = (
        config.footer_logo_full if use_separate_footer_logo else config.logo_full
    )
    return {
        "siteTitle": config.site_title or school_name,
        "tagline": config.tagline,
        # EIIN lives on the school profile row (core.SystemConfig); the
        # website only reads it — the footer shows it, nothing here edits it.
        "eiinNumber": getattr(school, "eiin_number", "") or "",
        "themeKey": config.theme_key,
        "logoUrl": photo_url(config.logo),
        "logoFullUrl": photo_url(config.logo_full),
        "footerLogoUrl": photo_url(footer_logo_effective),
        "footerLogoFullUrl": photo_url(footer_logo_full_effective),
        "useSeparateFooterLogo": use_separate_footer_logo,
        "faviconUrl": photo_url(config.favicon),
        # Management-only raw paths (the public payload ignores these).
        "logoPath": config.logo,
        "logoFullPath": config.logo_full,
        "footerLogoPath": config.footer_logo,
        "footerLogoFullPath": config.footer_logo_full,
        "logoMode": config.logo_mode or "icon",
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
        "footerSections": footer_sections_data(config),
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
        "navNesting": dict(config.nav_nesting or {}),
        "navLabels": dict(config.nav_labels or {}),
        # The built-in FIXED_NAV labels, so the admin panel edits against the
        # same defaults the public nav actually renders (single source).
        "defaultNavLabels": {item["key"]: item["label"] for item in FIXED_NAV},
        "contentVersion": config.content_version,
    }


def slide_data(slide):
    return {
        "id": slide.pk,
        "imagePath": slide.image,
        "imageUrl": photo_url(slide.image),
        "eyebrow": slide.eyebrow,
        "title": slide.title,
        "subtitle": slide.subtitle,
        "ctaLabel": slide.cta_label,
        "ctaUrl": slide.cta_url,
        "secondaryCtaLabel": slide.secondary_cta_label,
        "secondaryCtaUrl": slide.secondary_cta_url,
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


def notice_data(notice):
    return {
        "id": notice.pk,
        "text": notice.text,
        "url": notice.url,
        "isActive": notice.is_active,
        "sortOrder": notice.sort_order,
    }


def feature_data(feature):
    return {
        "id": feature.pk,
        "icon": feature.icon,
        "title": feature.title,
        "body": feature.body,
        "isActive": feature.is_active,
        "sortOrder": feature.sort_order,
    }


def testimonial_data(testimonial):
    return {
        "id": testimonial.pk,
        "quote": testimonial.quote,
        "name": testimonial.name,
        "role": testimonial.role,
        "photoPath": testimonial.photo,
        "photoUrl": photo_url(testimonial.photo),
        "isActive": testimonial.is_active,
        "sortOrder": testimonial.sort_order,
    }


def faq_data(faq):
    return {
        "id": faq.pk,
        "question": faq.question,
        "answer": faq.answer,
        "isActive": faq.is_active,
        "sortOrder": faq.sort_order,
    }


def site_news_event_data(row):
    """Public board shape — same keys the /notices page has always read.

    Intentionally mirrors the old ``events.public.public_event_data`` shape
    (kind/kindLabel/publishedOn/…) so the site views keep working untouched;
    these rows are always public-audience (website visitors only).
    """
    return {
        "id": row.pk,
        "kind": row.type,
        "kindLabel": row.get_type_display(),
        "title": row.title,
        "body": row.description,
        "publishedOn": as_date_iso(row.created_at.date()),
        "eventDate": as_date_iso(row.event_date),
        "location": row.location,
        "imageUrl": photo_url(row.image),
        "audience": "public",
        # Anchor to the full card so the compact home preview can link to it.
        "url": f"/notices#notice-{row.pk}",
        "isUpcoming": row.event_date >= local_today(),
    }


def news_event_admin_data(row):
    """Super-admin row for the Website → News & Events tab."""
    return {
        "id": row.pk,
        "title": row.title,
        "description": row.description,
        "eventDate": as_date_iso(row.event_date),
        "type": row.type,
        "location": row.location,
        "image": row.image,
        "imageUrl": photo_url(row.image),
        "isPublished": row.is_published,
    }


def admission_spotlight_data(admission, home=None):
    """Home-page admission spotlight built from the Admission page content.

    The home block reuses ``AdmissionContent`` (one source of truth); only the
    heading/lead can be overridden from Home Content. Requirements are trimmed
    to the four most useful bullets so the block stays compact.
    """
    if admission is None:
        admission = AdmissionContent(pk=1)
    heading = (home.admission_heading if home else "") or admission.heading
    body = (home.admission_body if home else "") or admission.intro
    return {
        "heading": heading,
        "body": body,
        "requirements": list(admission.requirements or [])[:4],
        "deadline": as_date_iso(admission.deadline),
        "applyUrl": admission.apply_url,
        "brochureUrl": photo_url(admission.brochure),
        "imageUrl": photo_url(admission.image),
    }


def home_data(home):
    if home is None:
        home = HomeContent(pk=1)
    return {
        "heroMode": home.hero_mode or "slider",
        "heroInterval": home.hero_interval,
        "statsHeading": home.stats_heading,
        "statsBody": home.stats_body,
        "aboutEyebrow": home.about_eyebrow,
        "aboutHeading": home.about_heading,
        "aboutBody": home.about_body,
        "aboutImagePath": home.about_image,
        "aboutImageUrl": photo_url(home.about_image),
        "aboutCtaLabel": home.about_cta_label,
        "aboutCtaUrl": home.about_cta_url,
        "messageTeaserHeading": home.message_teaser_heading,
        "messageTeaserRole": home.message_teaser_role,
        "messageTeaserCtaLabel": home.message_teaser_cta_label,
        "messageTeaserCtaUrl": home.message_teaser_cta_url,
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
        "mapHeading": home.map_heading,
        "mapBody": home.map_body,
        "mapEmbed": home.map_embed,
        "mapUrl": home.map_url,
        "mapCampusId": home.map_campus_id,
        "admissionHeading": home.admission_heading,
        "admissionBody": home.admission_body,
        "featuresHeading": home.features_heading,
        "featuresBody": home.features_body,
        "noticeBoardHeading": home.notice_board_heading,
        "noticeBoardBody": home.notice_board_body,
        "noticeBoardLimit": home.notice_board_limit,
        "testimonialsHeading": home.testimonials_heading,
        "testimonialsBody": home.testimonials_body,
        "faqHeading": home.faq_heading,
        "faqBody": home.faq_body,
        "sections": home_sections(home),
        "sectionOrder": home_section_order(home),
    }


def normalise_home_section_order(values):
    """Valid, de-duplicated block order with hero pinned first.

    Unknown keys are dropped and missing blocks are appended in the canonical
    order, so a stale/partial list can never hide a section.
    """
    order = []
    for key in values or []:
        if key in HOME_SECTION_KEYS and key not in order:
            order.append(key)
    for key in HOME_SECTION_KEYS:
        if key not in order:
            order.append(key)
    return ["hero"] + [key for key in order if key != "hero"]


def home_section_order(home):
    """Stored drag-and-drop order for the public home page."""
    if home is None:
        home = HomeContent(pk=1)
    return normalise_home_section_order(home.section_order)


def home_sections(home):
    """Which home-page sections the public site should render."""
    if home is None:
        home = HomeContent(pk=1)
    return {
        "hero": home.show_hero,
        "admission": home.show_admission,
        "stats": home.show_stats,
        "about": home.show_about,
        "messages": home.show_messages,
        "features": home.show_features,
        "noticeBoard": home.show_notice_board,
        "testimonials": home.show_testimonials,
        "campuses": home.show_campuses,
        "maps": home.show_maps,
        "gallery": home.show_gallery,
        "faq": home.show_faq,
        "cta": home.show_cta,
    }


def home_map_data(home):
    """Public shape for the "Find us" map block.

    The super admin either picks a campus (its address becomes the embed) or
    pastes a Google Maps embed/iframe; custom embeds win over the campus.
    """
    if home is None:
        home = HomeContent(pk=1)
    campus = home.map_campus if home.map_campus_id else None
    heading = home.map_heading
    if not heading and campus:
        heading = f"Find {campus.name}"
    embed_src = _map_embed_src(home.map_embed)
    if not embed_src and campus and campus.map_embed:
        embed_src = campus.map_embed
    if not embed_src and campus and campus.address:
        embed_src = (
            "https://www.google.com/maps?q="
            + quote_plus(campus.address)
            + "&output=embed"
        )
    if not embed_src and home.map_url and (
        "output=embed" in home.map_url or "/maps/embed" in home.map_url
    ):
        embed_src = home.map_url
    return {
        "heading": heading,
        "body": home.map_body,
        "campusName": campus.name if campus else "",
        "address": campus.address if campus else "",
        "mapUrl": campus.map_url if campus and campus.map_url else home.map_url,
        "embedSrc": embed_src,
    }


def campus_data(campus):
    return {
        "id": campus.pk,
        "name": campus.name,
        "address": campus.address,
        "phone": campus.phone,
        "phones": [part.strip() for part in (campus.phone or "").split(",") if part.strip()],
        "email": campus.email,
        "imageUrl": photo_url(campus.image),
        "imagePath": campus.image,
        "mapUrl": campus.map_url,
        "mapEmbedSrc": campus.map_embed,
        "facilities": list(campus.facilities or []),
        "isMain": campus.is_main,
        "isActive": campus.is_active,
        "sortOrder": campus.sort_order,
    }


def committee_member_data(member):
    return {
        "id": member.pk,
        "position": member.position,
        "name": member.name,
        "designation": member.designation,
        "phone": member.phone,
        "email": member.email,
        "note": member.note,
        "photoPath": member.photo,
        "photoUrl": photo_url(member.photo),
        "isActive": member.is_active,
        "sortOrder": member.sort_order,
        "treeLevel": member.tree_level,
    }


def trustee_summary_data(trustee):
    """List fields for the Board of Trustees page.

    The long ``career``/``message`` texts are deliberately left out of the
    aggregate payload — the profile endpoint serves them.
    """
    return {
        "id": trustee.pk,
        "slug": trustee.slug,
        "position": trustee.position,
        "name": trustee.name,
        "designation": trustee.designation,
        "phone": trustee.phone,
        "email": trustee.email,
        "note": trustee.note,
        "photoPath": trustee.photo,
        "photoUrl": photo_url(trustee.photo),
        "isActive": trustee.is_active,
        "sortOrder": trustee.sort_order,
        "treeLevel": trustee.tree_level,
    }


def trustee_detail_data(trustee):
    """Full trustee record for the profile page + the CMS editor."""
    data = trustee_summary_data(trustee)
    data.update({"career": trustee.career, "message": trustee.message})
    return data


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
        "sections": list(about.sections or []),
        "establishedYear": about.established_year,
        "imagePath": about.image,
        "imageUrl": photo_url(about.image),
    }


def page_copy_data(copy):
    """Hero titles/leads for the pages whose headings used to be hardcoded."""
    return {
        "noticesHeading": copy.notices_heading,
        "noticesLead": copy.notices_lead,
        "galleryHeading": copy.gallery_heading,
        "galleryLead": copy.gallery_lead,
        "messagesHeading": copy.messages_heading,
        "committeeHeading": copy.committee_heading,
        "committeeLead": copy.committee_lead,
        "trusteesHeading": copy.trustees_heading,
        "trusteesLead": copy.trustees_lead,
        "contactHeading": copy.contact_heading,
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
        "brochureUrl": photo_url(admission.brochure),
        "imagePath": admission.image,
        "imageUrl": photo_url(admission.image),
    }


def digi_class_data(content, items=None, sections=None):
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
        "sections": [
            section if isinstance(section, dict) else digi_section_data(section)
            for section in (sections if sections is not None else [])
        ],
    }
    return payload


def digi_section_data(section):
    return {
        "id": section.pk,
        "key": section.key,
        "title": section.title,
        "subtitle": section.subtitle,
        "sortOrder": section.sort_order,
        "isActive": section.is_active,
    }


def digi_item_data(item):
    return {
        "id": item.pk,
        "title": item.title,
        "description": item.description,
        "imagePath": item.image,
        "imageUrl": photo_url(item.image),
        "link": item.link,
        "category": item.category,
        "group": item.group,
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
        # Normalised https-only iframe src — the public site renders a plain
        # <iframe> from this and never v-html's the raw embed string.
        "mapEmbedSrc": _map_embed_src(info.map_embed),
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


_IFRAME_SRC_RE = re.compile(r"""src\s*=\s*["']([^"']+)["']""", re.IGNORECASE)


def _map_embed_src(value):
    """Normalise a pasted iframe (or bare URL) into a safe iframe ``src``."""
    text = _sanitise_map_embed(value)
    if not text:
        return ""
    match = _IFRAME_SRC_RE.search(text)
    source = (match.group(1) if match else text).strip()
    if not source.lower().startswith(("https://", "http://")):
        return ""
    return source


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
