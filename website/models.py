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
    logo = models.CharField(max_length=255, blank=True)  # relative path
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
    hidden_nav_keys = models.JSONField(default=list, blank=True)  # ['digi-class', ...]

    class Meta:
        verbose_name = "Website Config"
        verbose_name_plural = "Website Configs"

    def __str__(self):
        return "Website Config"


class HeroSlide(TimeStampedModel):
    image = models.CharField(max_length=255, blank=True)
    title = models.CharField(max_length=255)
    subtitle = models.CharField(max_length=512, blank=True)
    cta_label = models.CharField(max_length=64, blank=True)
    cta_url = models.CharField(max_length=255, blank=True)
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


class HomeContent(SingletonModel):
    """Home-page section texts (hero slides / stats / campuses live separately)."""

    about_eyebrow = models.CharField(max_length=64, blank=True)
    about_heading = models.CharField(max_length=255, blank=True)
    about_body = models.TextField(blank=True)
    about_image = models.CharField(max_length=255, blank=True)
    about_cta_label = models.CharField(max_length=64, blank=True)
    message_teaser_heading = models.CharField(max_length=255, blank=True)
    gallery_heading = models.CharField(max_length=255, blank=True)
    gallery_limit = models.PositiveIntegerField(default=6)
    cta_heading = models.CharField(max_length=255, blank=True)
    cta_body = models.TextField(blank=True)
    cta_label = models.CharField(max_length=64, blank=True)
    cta_url = models.CharField(max_length=255, blank=True)
    cta_image = models.CharField(max_length=255, blank=True)
    campus_heading = models.CharField(max_length=255, blank=True)
    campus_body = models.TextField(blank=True)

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
    facilities = models.JSONField(default=list, blank=True)  # ["Library", "Science Lab"]
    is_main = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ("sort_order", "id")

    def __str__(self):
        return self.name


class AboutContent(SingletonModel):
    eyebrow = models.CharField(max_length=64, blank=True)
    heading = models.CharField(max_length=255, blank=True)
    intro = models.TextField(blank=True)
    history = models.TextField(blank=True)
    mission = models.TextField(blank=True)
    vision = models.TextField(blank=True)
    values = models.JSONField(default=list, blank=True)  # [{"title","body"}]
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

    role = models.CharField(max_length=20, choices=Role.choices)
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


class DigiClassItem(TimeStampedModel):
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    image = models.CharField(max_length=255, blank=True)
    link = models.URLField(blank=True)
    category = models.CharField(max_length=64, blank=True)  # 'Smart Board', 'Computer Lab'
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ("sort_order", "id")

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
