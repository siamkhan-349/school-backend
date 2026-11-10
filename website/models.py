"""Public-website content models.

Single-school site content: every editable text/image the public pages
render. Repeatable small lists (stats, facilities, steps …) are JSONField
lists rather than extra tables; long text is plain text where ``\n`` means
a paragraph — no raw HTML is ever accepted or rendered, which removes
stored XSS by construction.

Singleton content rows use the same ``pk = 1`` trick as SystemConfig /
SmsBalance so there is exactly one instance without a settings table.
"""

from django.db import models
from django.utils.text import slugify

from core.models import TimeStampedModel


class SingletonModel(TimeStampedModel):
    """Timestamped model with exactly one row (pk forced to 1)."""

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)


class WebsiteConfig(SingletonModel):
    """Global site settings: theme, branding, SEO, nav visibility, publish flag."""

    is_published = models.BooleanField(default=False)
    # Int bumped on every content write; drives the public ETag so caches
    # (and the browser) can 304 untouched pages.
    content_version = models.PositiveIntegerField(default=1)
    theme_key = models.CharField(max_length=32, default="classic")
    site_title = models.CharField(max_length=255, blank=True)  # blank → school name
    tagline = models.CharField(max_length=255, blank=True)
    logo = models.CharField(max_length=255, blank=True)  # compact mark (icon only)
    logo_full = models.CharField(max_length=255, blank=True)  # full lockup: icon + name + tagline
    # 'icon' → show the mark next to site title/tagline; 'full' → show the
    # complete lockup image as-is (title/tagline already baked into it).
    logo_mode = models.CharField(max_length=10, default="icon")
    favicon = models.CharField(max_length=255, blank=True)
    primary_color = models.CharField(max_length=7, blank=True)  # #RRGGBB override
    secondary_color = models.CharField(max_length=7, blank=True)
    footer_text = models.TextField(blank=True)
    facebook_url = models.URLField(blank=True)
    youtube_url = models.URLField(blank=True)
    instagram_url = models.URLField(blank=True)
    whatsapp_number = models.CharField(max_length=32, blank=True)
    meta_title = models.CharField(max_length=255, blank=True)
    meta_description = models.TextField(blank=True)
    og_image = models.CharField(max_length=255, blank=True)
    hidden_nav_keys = models.JSONField(default=list, blank=True)  # ['digital-class', ...]
    # Menu nesting: child key → parent key, e.g.
    # {"committee": "about", "messages": "about"}. One level only. Keys are
    # the same ones the nav uses (fixed keys + custom-page slugs).
    nav_nesting = models.JSONField(default=dict, blank=True)
    # Menu label overrides: fixed nav key → custom display label, e.g.
    # {"home": "হোম"}. Keys missing here fall back to the FIXED_NAV labels.
    # Custom pages already carry their own title, so this map is fixed-key only.
    nav_labels = models.JSONField(default=dict, blank=True)
    # Which footer columns render on the public site: quickLinks / campuses /
    # contact / socials (bool each). Missing keys default to True so older
    # rows and hand-edited JSON never hide a column by accident.
    footer_sections = models.JSONField(default=dict, blank=True)
    # Footer logo source: False (default) reuses the shared navbar logo;
    # True renders the footer-only pair below instead. The shared
    # ``logo_mode`` (icon vs full) applies to whichever pair is active.
    use_separate_footer_logo = models.BooleanField(default=False)
    footer_logo = models.CharField(max_length=255, blank=True)
    footer_logo_full = models.CharField(max_length=255, blank=True)

    class Meta:
        verbose_name = "Website Config"
        verbose_name_plural = "Website Configs"

    def __str__(self):
        return "Website Config"


class HeroSlide(TimeStampedModel):
    image = models.CharField(max_length=255, blank=True)
    # Small badge text shown above the title (e.g. "Welcome to ...").
    eyebrow = models.CharField(max_length=80, blank=True)
    title = models.CharField(max_length=255)
    subtitle = models.CharField(max_length=512, blank=True)
    cta_label = models.CharField(max_length=64, blank=True)
    cta_url = models.CharField(max_length=255, blank=True)
    # Second (ghost) button; blank label keeps the default "Learn More" CTA.
    secondary_cta_label = models.CharField(max_length=64, blank=True)
    secondary_cta_url = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ("sort_order", "id")

    def __str__(self):
        return self.title


class SiteStat(TimeStampedModel):
    label = models.CharField(max_length=64)
    value = models.CharField(max_length=32)
    icon = models.CharField(max_length=32, blank=True)
    sort_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("sort_order", "id")

    def __str__(self):
        return f"{self.label}: {self.value}"


class SiteNotice(TimeStampedModel):
    """Scrolling notice-bar item (admission open, discount, holiday …).

    Plain text only; no HTML. ``url`` is optional — a blank link renders the
    notice as static text in the ticker instead of a link.
    """

    text = models.CharField(max_length=200)
    url = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ("sort_order", "id")
        verbose_name = "Site Notice"
        verbose_name_plural = "Site Notices"

    def __str__(self):
        return self.text


class SiteNewsEvent(TimeStampedModel):
    """One card of the public ``/notices`` board (news, event, exam, meeting …).

    The public board is fed **only** by this table — the school-management
    Notice & Events module (``events.Event``) is internal (panels + SMS) and
    never reaches the public site. The super admin manages the board here,
    in the Website → News & Events tab.
    """

    class Kind(models.TextChoices):
        NOTICE = "notice", "Notice"
        NEWS = "news", "News"
        EVENT = "event", "Event"
        EXAM = "exam", "Exam"
        MEETING = "meeting", "Meeting"

    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    event_date = models.DateField(db_index=True)
    type = models.CharField(
        max_length=10, choices=Kind.choices, default=Kind.NOTICE, db_index=True
    )
    location = models.CharField(max_length=128, blank=True)
    # Path under photos/news/<file> (see uploads.save_image kind "news").
    image = models.CharField(max_length=255, blank=True)
    is_published = models.BooleanField(default=False, db_index=True)

    class Meta:
        ordering = ("-event_date", "-id")
        verbose_name = "Site News / Event"
        verbose_name_plural = "Site News & Events"

    def __str__(self):
        return self.title


class SiteFeature(TimeStampedModel):
    """One "Why choose us" card (title + short body + optional icon)."""

    icon = models.CharField(max_length=32, blank=True)  # emoji or short label
    title = models.CharField(max_length=255)
    body = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ("sort_order", "id")
        verbose_name = "Site Feature"
        verbose_name_plural = "Site Features"

    def __str__(self):
        return self.title


class SiteTestimonial(TimeStampedModel):
    """Parent / student / alumni quote shown on the home page."""

    quote = models.TextField()
    name = models.CharField(max_length=255)
    role = models.CharField(max_length=128, blank=True)  # Parent, Class 10 student …
    photo = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ("sort_order", "id")
        verbose_name = "Site Testimonial"
        verbose_name_plural = "Site Testimonials"

    def __str__(self):
        return f"{self.name}: {self.quote[:40]}"


class SiteFaq(TimeStampedModel):
    """One question/answer row for the home-page FAQ accordion."""

    question = models.CharField(max_length=255)
    answer = models.TextField()
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ("sort_order", "id")
        verbose_name = "Site FAQ"
        verbose_name_plural = "Site FAQs"

    def __str__(self):
        return self.question


class HomeContent(SingletonModel):
    """Home-page section texts (hero slides / stats / campuses live separately)."""

    # 'slider' → rotate through every active slide; 'single' → show only the
    # first active slide (lowest sort order) as a static hero image.
    hero_mode = models.CharField(max_length=10, default="slider")
    # Seconds each slide stays visible in slider mode (2–20).
    hero_interval = models.PositiveIntegerField(default=6)
    # Stats band copy (title + subtitle); the numbers live in SiteStat rows.
    stats_heading = models.CharField(max_length=255, blank=True)
    stats_body = models.TextField(blank=True)
    about_eyebrow = models.CharField(max_length=64, blank=True)
    about_heading = models.CharField(max_length=255, blank=True)
    about_body = models.TextField(blank=True)
    about_image = models.CharField(max_length=255, blank=True)
    about_cta_label = models.CharField(max_length=64, blank=True)
    # Where the about teaser's "read more" link points (defaults to /about).
    about_cta_url = models.CharField(max_length=255, blank=True)
    message_teaser_heading = models.CharField(max_length=255, blank=True)
    # Which message the home teaser features: "" = auto (principal first),
    # or "chairperson" / "principal" to pin one explicitly.
    message_teaser_role = models.CharField(max_length=40, blank=True)
    message_teaser_cta_label = models.CharField(max_length=64, blank=True)
    message_teaser_cta_url = models.CharField(max_length=255, blank=True)
    gallery_heading = models.CharField(max_length=255, blank=True)
    gallery_limit = models.PositiveIntegerField(default=6)
    cta_heading = models.CharField(max_length=255, blank=True)
    cta_body = models.TextField(blank=True)
    cta_label = models.CharField(max_length=64, blank=True)
    cta_url = models.CharField(max_length=255, blank=True)
    cta_image = models.CharField(max_length=255, blank=True)
    campus_heading = models.CharField(max_length=255, blank=True)
    campus_body = models.TextField(blank=True)
    # "Find us" map block: either one campus location or a pasted embed.
    map_heading = models.CharField(max_length=255, blank=True)
    map_body = models.TextField(blank=True)
    map_embed = models.TextField(blank=True)
    map_url = models.URLField(blank=True)
    map_campus = models.ForeignKey(
        "Campus",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        help_text="Campus whose address is shown on the home-page map.",
    )

    # Admission spotlight (reuses AdmissionContent; these are the home-only
    # heading/lead so the home block can differ from the Admission page).
    admission_heading = models.CharField(max_length=255, blank=True)
    admission_body = models.TextField(blank=True)
    # Why choose us / features band.
    features_heading = models.CharField(max_length=255, blank=True)
    features_body = models.TextField(blank=True)
    # Notice & events board preview.
    notice_board_heading = models.CharField(max_length=255, blank=True)
    notice_board_body = models.TextField(blank=True)
    notice_board_limit = models.PositiveIntegerField(default=5)
    # Testimonials band.
    testimonials_heading = models.CharField(max_length=255, blank=True)
    testimonials_body = models.TextField(blank=True)
    # FAQ accordion.
    faq_heading = models.CharField(max_length=255, blank=True)
    faq_body = models.TextField(blank=True)

    # Drag-and-drop order of the public home-page blocks; hero is always first.
    section_order = models.JSONField(default=list, blank=True)

    # Section visibility for the public home page. Turning a section off only
    # hides it — its content stays stored, so switching it back on restores the
    # page exactly as it was.
    show_hero = models.BooleanField(default=True)
    show_admission = models.BooleanField(default=True)
    show_stats = models.BooleanField(default=True)
    show_about = models.BooleanField(default=True)
    show_messages = models.BooleanField(default=True)
    show_features = models.BooleanField(default=True)
    show_notice_board = models.BooleanField(default=True)
    show_testimonials = models.BooleanField(default=True)
    show_campuses = models.BooleanField(default=True)
    show_maps = models.BooleanField(default=True)
    show_gallery = models.BooleanField(default=True)
    show_faq = models.BooleanField(default=True)
    show_cta = models.BooleanField(default=True)

    class Meta:
        verbose_name = "Home Content"
        verbose_name_plural = "Home Contents"

    def __str__(self):
        return "Home Content"


class Campus(TimeStampedModel):
    name = models.CharField(max_length=255)
    address = models.CharField(max_length=512, blank=True)
    phone = models.CharField(max_length=64, blank=True)
    email = models.EmailField(blank=True)
    image = models.CharField(max_length=255, blank=True)
    map_url = models.URLField(blank=True)
    # Resolved iframe src for ``map_url`` — a share link is converted to the
    # classic ``output=embed`` URL on save so the public map can render it.
    map_embed = models.TextField(blank=True)
    facilities = models.JSONField(default=list, blank=True)  # ["Library", "Science Lab"]
    is_main = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ("sort_order", "id")

    def __str__(self):
        return self.name


class CommitteeMember(TimeStampedModel):
    """Managing-committee member, grouped by ``position`` on the public page.

    One row per person so a position can hold several names; optional contact
    fields are plain text/link values, no HTML.
    """

    position = models.CharField(max_length=128)  # Chairperson, Member Secretary …
    name = models.CharField(max_length=255)
    designation = models.CharField(max_length=255, blank=True)  # extra title / podobi
    phone = models.CharField(max_length=64, blank=True)
    email = models.EmailField(blank=True)
    note = models.TextField(blank=True)  # any other information
    photo = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)
    # Modern public page renders an inverted tree: this is the band number the
    # member sits on (1 = biggest/first band, 2, 3 …). Admin-controlled.
    tree_level = models.PositiveSmallIntegerField(default=1)

    class Meta:
        ordering = ("sort_order", "id")
        verbose_name = "Committee Member"
        verbose_name_plural = "Committee Members"

    def __str__(self):
        return f"{self.position} — {self.name}"


def trustee_slug_base(trustee, slug=None):
    """URL slug for a trustee profile: explicit value, else the name.

    Non-Latin names (e.g. Bangla) slugify to an empty string, so they fall
    back to ``trustee-<pk>`` (or ``trustee`` for an unsaved row).
    """
    base = slugify(slug or trustee.name or "") or f"trustee-{trustee.pk or ''}".rstrip("-")
    return base[:130] or "trustee"


def unique_trustee_slug(trustee, slug=None):
    """``slug_base`` plus ``-2``, ``-3`` … so the same name can repeat."""
    base = trustee_slug_base(trustee, slug)
    candidate = base
    suffix = 2
    while Trustee.objects.filter(slug=candidate).exclude(pk=trustee.pk).exists():
        tail = f"-{suffix}"
        candidate = f"{base[: 130 - len(tail)]}{tail}"
        suffix += 1
    return candidate


class Trustee(TimeStampedModel):
    """Board-of-Trustees member with a public profile page.

    Same shape as ``CommitteeMember`` (so the list page can reuse the card
    design) plus a ``slug`` for the profile URL and two long-text fields that
    only the profile page renders: ``career`` (biography) and ``message``
    (optional personal statement). Both are plain text, ``\\n`` = paragraph.
    """

    position = models.CharField(max_length=128)  # Chairman, Trustee, Member …
    name = models.CharField(max_length=255)
    # Profile URL: /board-of-trustees/<slug>. Blank → derived from the name.
    slug = models.SlugField(max_length=140, unique=True, blank=True)
    designation = models.CharField(max_length=255, blank=True)  # extra title / podobi
    phone = models.CharField(max_length=64, blank=True)
    email = models.EmailField(blank=True)
    note = models.TextField(blank=True)  # short line shown on the card
    career = models.TextField(blank=True)  # biography — profile page only
    message = models.TextField(blank=True)  # optional message — profile page only
    photo = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)
    # Same band meaning as CommitteeMember: which row the card sits on.
    tree_level = models.PositiveSmallIntegerField(default=1)

    class Meta:
        ordering = ("sort_order", "id")
        verbose_name = "Trustee"
        verbose_name_plural = "Trustees"

    def __str__(self):
        return f"{self.position} — {self.name}"

    def save(self, *args, **kwargs):
        # Always keep a unique, non-empty slug so the public profile is
        # reachable by URL.
        base = trustee_slug_base(self, self.slug)
        if self.pk and not self.slug:
            base = f"trustee-{self.pk}"
        self.slug = unique_trustee_slug(self, base)
        super().save(*args, **kwargs)


class AboutContent(SingletonModel):
    eyebrow = models.CharField(max_length=64, blank=True)
    heading = models.CharField(max_length=255, blank=True)
    intro = models.TextField(blank=True)
    history = models.TextField(blank=True)
    mission = models.TextField(blank=True)
    vision = models.TextField(blank=True)
    values = models.JSONField(default=list, blank=True)  # [{"title","body"}]
    # Extra About-page blocks (facilities, support services …) {"title","body"}.
    sections = models.JSONField(default=list, blank=True)
    established_year = models.CharField(max_length=8, blank=True)
    image = models.CharField(max_length=255, blank=True)

    class Meta:
        verbose_name = "About Content"
        verbose_name_plural = "About Contents"

    def __str__(self):
        return "About Content"


class SiteMessage(TimeStampedModel):
    class Role(models.TextChoices):
        CHAIRPERSON = "chairperson", "Chairperson"
        PRINCIPAL = "principal", "Principal"

    # Free-form grouping key ("chairperson", "principal", "founder", …) so a
    # school can publish a message for any of its people, not just two slots.
    # The Role constants stay as fallbacks for the home teaser.
    role = models.CharField(max_length=64, db_index=True)
    name = models.CharField(max_length=255)
    designation = models.CharField(max_length=255, blank=True)
    photo = models.CharField(max_length=255, blank=True)
    body = models.TextField()  # plain text, \n = paragraph
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ("sort_order", "id")

    def __str__(self):
        return f"{self.role}: {self.name}"


class AdmissionContent(SingletonModel):
    heading = models.CharField(max_length=255, blank=True)
    intro = models.TextField(blank=True)
    requirements = models.JSONField(default=list, blank=True)
    steps = models.JSONField(default=list, blank=True)  # [{"title","body"}]
    fee_note = models.TextField(blank=True)
    deadline = models.DateField(null=True, blank=True)
    apply_url = models.URLField(blank=True)
    brochure = models.CharField(max_length=255, blank=True)  # uploaded PDF path
    image = models.CharField(max_length=255, blank=True)

    class Meta:
        verbose_name = "Admission Content"
        verbose_name_plural = "Admission Contents"

    def __str__(self):
        return "Admission Content"


class WebPageCopy(SingletonModel):
    """Editable hero titles/leads for public pages whose headings used to be
    hardcoded in the templates — notices, gallery, messages, committee, contact.
    Blank fields fall back to the in-page defaults."""

    notices_heading = models.CharField(max_length=255, blank=True)
    notices_lead = models.TextField(blank=True)
    gallery_heading = models.CharField(max_length=255, blank=True)
    gallery_lead = models.CharField(max_length=255, blank=True)
    messages_heading = models.CharField(max_length=255, blank=True)
    committee_heading = models.CharField(max_length=255, blank=True)
    committee_lead = models.TextField(blank=True)
    trustees_heading = models.CharField(max_length=255, blank=True)
    trustees_lead = models.TextField(blank=True)
    contact_heading = models.CharField(max_length=255, blank=True)

    class Meta:
        verbose_name = "Web Page Copy"
        verbose_name_plural = "Web Page Copy"

    def __str__(self):
        return "Web Page Copy"


class DigiClassContent(SingletonModel):
    heading = models.CharField(max_length=255, blank=True)
    intro = models.TextField(blank=True)
    body = models.TextField(blank=True)
    image = models.CharField(max_length=255, blank=True)
    video_url = models.URLField(blank=True)

    class Meta:
        verbose_name = "Digital Class Content"
        verbose_name_plural = "Digital Class Contents"

    def __str__(self):
        return "Digital Class Content"


class DigiClassSection(TimeStampedModel):
    """A titled group of Digital Class cards (e.g. "Facilities & technology").

    Sections are editable from the panel: each one becomes a heading + lead on
    the public page, and items pick their section through ``DigiClassItem.group``
    (the section ``key``). Keys are generated from the title and never edited,
    so renaming a section keeps its items attached.
    """

    key = models.SlugField(max_length=64, unique=True)
    title = models.CharField(max_length=255)
    subtitle = models.TextField(blank=True)
    sort_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("sort_order", "id")

    def __str__(self):
        return self.title


class DigiClassItem(TimeStampedModel):
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    image = models.CharField(max_length=255, blank=True)
    link = models.URLField(blank=True)
    category = models.CharField(max_length=64, blank=True)  # 'Smart Board', 'Computer Lab'
    # Section key from DigiClassSection; free-form so a new section needs no
    # item migration. Unknown keys fall back to the first section on write.
    group = models.CharField(max_length=64, default="facility")
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        # Cards are ordered inside their own section; sections use their own
        # ordering above. A global order would make one section's numbers
        # continue into the next one.
        ordering = ("group", "sort_order", "id")

    def __str__(self):
        return self.title


class GalleryAlbum(TimeStampedModel):
    title = models.CharField(max_length=255)
    slug = models.SlugField(max_length=255, unique=True)
    description = models.TextField(blank=True)
    cover = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ("sort_order", "id")

    def __str__(self):
        return self.title


class GalleryImage(TimeStampedModel):
    album = models.ForeignKey(GalleryAlbum, related_name="images", on_delete=models.CASCADE)
    image = models.CharField(max_length=255)
    caption = models.CharField(max_length=255, blank=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ("sort_order", "id")

    def __str__(self):
        return f"{self.album_id}: {self.caption or self.image}"


class ContactInfo(SingletonModel):
    address = models.CharField(max_length=512, blank=True)
    phones = models.JSONField(default=list, blank=True)
    email = models.EmailField(blank=True)
    office_hours = models.CharField(max_length=255, blank=True)
    # iframe src or embed html — sanitised in the serializer before rendering.
    map_embed = models.TextField(blank=True)
    map_url = models.URLField(blank=True)

    class Meta:
        verbose_name = "Contact Info"
        verbose_name_plural = "Contact Infos"

    def __str__(self):
        return "Contact Info"


class ContactMessage(TimeStampedModel):
    class Status(models.TextChoices):
        NEW = "new", "New"
        READ = "read", "Read"
        REPLIED = "replied", "Replied"

    name = models.CharField(max_length=255)
    email = models.EmailField()
    phone = models.CharField(max_length=32, blank=True)
    subject = models.CharField(max_length=255, blank=True)
    body = models.TextField()
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.NEW, db_index=True
    )
    email_sent = models.BooleanField(default=False)
    email_error = models.TextField(blank=True)
    ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ("-created_at", "id")

    def __str__(self):
        return f"{self.name} — {self.subject or self.email}"


class WebsiteEmailSettings(SingletonModel):
    """Per-school SMTP for the contact form. Password stored Fernet-encrypted."""

    host = models.CharField(max_length=255, blank=True)
    port = models.PositiveIntegerField(default=587)
    username = models.CharField(max_length=255, blank=True)
    password = models.CharField(max_length=512, blank=True)  # encrypted at rest
    use_tls = models.BooleanField(default=True)
    use_ssl = models.BooleanField(default=False)
    from_name = models.CharField(max_length=255, blank=True)
    from_email = models.EmailField(blank=True)
    to_email = models.EmailField(blank=True)  # where contact form lands
    reply_to = models.EmailField(blank=True)

    class Meta:
        verbose_name = "Website Email Settings"
        verbose_name_plural = "Website Email Settings"

    def __str__(self):
        return f"SMTP: {self.host or 'not configured'}"


class CustomPage(TimeStampedModel):
    slug = models.SlugField(max_length=120, unique=True)
    title = models.CharField(max_length=255)
    hero_image = models.CharField(max_length=255, blank=True)
    body = models.TextField(blank=True)  # plain text, \n = paragraph
    is_published = models.BooleanField(default=True)
    show_in_nav = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)
    meta_title = models.CharField(max_length=255, blank=True)
    meta_description = models.TextField(blank=True)

    class Meta:
        ordering = ("sort_order", "id")

    def __str__(self):
        return f"/{self.slug} — {self.title}"
