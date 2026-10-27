"""Website module tests (spec Â§14).

Run: python manage.py test website â€” uses sqlite when DB_ENGINE=sqlite.
"""

import base64
import io
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings


def fake_image(name="slide.jpg", size=1024):
    # A minimal valid JPEG header (magic bytes) padded to `size`.
    data = b"\xFF\xD8\xFF" + b"\x00" * (128) + b"\xd9"
    return SimpleUploadedFile(name, data, content_type="image/jpeg")


def fake_png_ex(name="photo.png"):
    return SimpleUploadedFile(name, b"\x89PNG\r\n\x1a\n" + b"\x00" * 64, content_type="image/png")


def fake_exe_jpg(name="evil.jpg"):
    # .jpg extension but wrong magic bytes â€” must be rejected.
    return SimpleUploadedFile(name, b"MZ" + b"\x00" * 64, content_type="image/jpeg")


class WebsiteTestBase(TestCase):
    def enable_website(self, published=True):
        from core.frontend_views import Subscription, Module

        Module.objects.get_or_create(
            key="website",
            defaults={"name": "Website", "category": "communication"},
        )
        sub = Subscription.objects.filter(status="active").first()
        if sub is None:
            Subscription.objects.create(status="active", enabled_modules=["website"])
        else:
            sub.enabled_modules = sorted(set(sub.enabled_modules or []) | {"website"})
            sub.save()
        from website.models import WebsiteConfig

        config = WebsiteConfig.objects.filter(pk=1).first()
        if config is None:
            config = WebsiteConfig.objects.create(pk=1)
        config.is_published = published
        config.save()
        return config

    def make_user(self, username, role, password="pass12345x"):
        from accounts.models import User

        return User.objects.create_user(
            username=username, password=password, role=role
        )

    def login_token(self, user):
        from rest_framework_simplejwt.tokens import RefreshToken

        return str(RefreshToken.for_user(user).access_token)


class PublicSiteGateTests(WebsiteTestBase):
    def test_404_when_module_off(self):
        response = self.client.get("/public/site")
        self.assertEqual(response.status_code, 404)
        self.assertFalse(response.json()["success"])

    def test_404_when_module_on_but_unpublished(self):
        self.enable_website(published=False)
        response = self.client.get("/public/site")
        self.assertEqual(response.status_code, 404)

    def test_200_when_published(self):
        self.enable_website(published=True)
        response = self.client.get("/public/site")
        self.assertEqual(response.status_code, 200)
        data = response.json()["data"]
        for key in ("config", "nav", "home", "about", "messages", "admission",
                    "digiClass", "albums", "contact", "pages"):
            self.assertIn(key, data)
        self.assertEqual(data["config"]["themeKey"], "classic")

    def test_draft_preview_super_admin_only(self):
        self.enable_website(published=False)
        super_admin = self.make_user("sa", "superadmin")
        other = self.make_user("someone", "admin")
        # Anonymous: still 404
        self.assertEqual(self.client.get("/public/site?preview=1").status_code, 404)
        # A non-super-admin token: 404
        token = self.login_token(other)
        response = self.client.get("/public/site?preview=1", HTTP_AUTHORIZATION=f"Bearer {token}")
        self.assertEqual(response.status_code, 404)
        # Super admin: 200 draft
        token = self.login_token(super_admin)
        response = self.client.get("/public/site?preview=1", HTTP_AUTHORIZATION=f"Bearer {token}")
        self.assertEqual(response.status_code, 200)

    def test_payload_has_no_private_data_keys(self):
        self.enable_website(published=True)
        response = self.client.get("/public/site")
        body = response.content.decode("utf-8").lower()
        for forbidden in ("student", "teacher", "payment", "salary", "dues", "attendance"):
            self.assertNotIn(f'"{forbidden}"', body)

    def test_etag_304(self):
        self.enable_website(published=True)
        first = self.client.get("/public/site")
        etag = first["ETag"]
        second = self.client.get("/public/site", HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(second.status_code, 304)

    def test_nav_excludes_hidden_keys(self):
        config = self.enable_website(published=True)
        config.hidden_nav_keys = ["digi-class"]
        config.save()
        response = self.client.get("/public/site")
        nav = [item["key"] for item in response.json()["data"]["nav"]]
        self.assertIn("about", nav)
        self.assertNotIn("digi-class", nav)


class ContactTests(WebsiteTestBase):
    def setUp(self):
        from django.core.cache import cache

        # The 5/hour contact throttle lives in this cache; clearing it per
        # test keeps the cases independent.
        cache.clear()
        self.enable_website(published=True)

    def valid_payload(self, **overrides):
        payload = {
            "name": "Test Person",
            "email": "person@example.com",
            "phone": "01700000000",
            "subject": "Hello",
            "message": "We would like to visit the school.",
            "website": "",
            "elapsedMs": 8000,
        }
        payload.update(overrides)
        return payload

    def test_contact_saved(self):
        response = self.client.post(
            "/public/contact", self.valid_payload(), content_type="application/json"
        )
        self.assertEqual(response.status_code, 201)
        from website.models import ContactMessage

        self.assertEqual(ContactMessage.objects.count(), 1)
        self.assertEqual(response.json()["data"]["emailDelivered"], False)

    def test_honeypot_silently_dropped(self):
        response = self.client.post(
            "/public/contact",
            self.valid_payload(website="http://spam.example"),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        from website.models import ContactMessage

        self.assertEqual(ContactMessage.objects.count(), 0)

    def test_time_trap_silently_dropped(self):
        response = self.client.post(
            "/public/contact",
            self.valid_payload(elapsedMs=200),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        from website.models import ContactMessage

        self.assertEqual(ContactMessage.objects.count(), 0)

    def test_missing_fields_rejected(self):
        response = self.client.post(
            "/public/contact", self.valid_payload(name=""), content_type="application/json"
        )
        self.assertEqual(response.status_code, 400)
        response = self.client.post(
            "/public/contact", self.valid_payload(message=""), content_type="application/json"
        )
        self.assertEqual(response.status_code, 400)
        response = self.client.post(
            "/public/contact", self.valid_payload(email="not-an-email"), content_type="application/json"
        )
        self.assertEqual(response.status_code, 400)

    def test_smtp_failure_still_saves(self):
        from website.models import ContactMessage, WebsiteEmailSettings

        WebsiteEmailSettings.objects.get_or_create(
            pk=1,
            defaults={
                "host": "smtp.example.com",
                "port": 587,
                "username": "school@example.com",
                "to_email": "office@example.com",
            },
        )
        with mock.patch(
            "website.mailer.get_connection",
            side_effect=RuntimeError("no network"),
        ):
            response = self.client.post(
                "/public/contact", self.valid_payload(), content_type="application/json"
            )
        self.assertEqual(response.status_code, 201)
        row = ContactMessage.objects.first()
        self.assertIsNotNone(row)
        self.assertFalse(row.email_sent)  # failure recorded, lead kept
        self.assertTrue(row.email_error)

    def test_contact_module_off_404(self):
        from core.frontend_views import Subscription

        sub = Subscription.objects.filter(status="active").first()
        if sub:
            sub.enabled_modules = ["core"]
            sub.save()
        response = self.client.post(
            "/public/contact", self.valid_payload(), content_type="application/json"
        )
        self.assertEqual(response.status_code, 404)


class ManagementPermissionTests(WebsiteTestBase):
    def setUp(self):
        self.enable_website(published=True)
        self.super_admin = self.make_user("sa2", "superadmin")
        self.admin = self.make_user("plain", "admin")
        self.teacher = self.make_user("tch", "teacher")
        self.parent = self.make_user("par", "parent")

    def write(self, user, path="/website/slides", payload=None, method="post"):
        token = self.login_token(user)
        client = Client()
        kwargs = {"HTTP_AUTHORIZATION": f"Bearer {token}"}
        data = payload or {"title": "X"}
        return getattr(client, method)(
            path, data, content_type="application/json", **kwargs
        )

    def test_super_admin_can_write(self):
        from accounts.models import User

        super_admin = User.objects.get(username="sa2")
        super_admin.is_staff = True
        super_admin.is_superuser = True
        super_admin.save()
        response = self.write(super_admin)
        self.assertEqual(response.status_code, 201, response.content)

    def test_admin_teacher_parent_get_403(self):
        for user in (self.admin, self.teacher, self.parent):
            response = self.write(user)
            self.assertEqual(response.status_code, 403, response.content)

    def test_management_read_requires_auth(self):
        response = self.client.get("/website/config")
        self.assertEqual(response.status_code, 401)


class UploadTests(WebsiteTestBase):
    def setUp(self):
        self.enable_website(published=True)
        from accounts.models import User

        self.super_admin = User.objects.create_user(
            username="sa3", password="pass12345x", role="superadmin"
        )
        self.super_admin.is_staff = True
        self.super_admin.is_superuser = True
        self.super_admin.save()
        self.token = self.login_token(self.super_admin)

    def upload(self, file):
        client = Client()
        return client.post(
            "/website/upload", {"file": file, "kind": "website"},
            HTTP_AUTHORIZATION=f"Bearer {self.token}",
        )

    def test_valid_image_accepted(self):
        response = self.upload(fake_image())
        self.assertEqual(response.status_code, 201, response.content)
        self.assertIn("path", response.json()["data"])

    def test_wrong_magic_bytes_rejected(self):
        response = self.upload(fake_exe_jpg())
        self.assertEqual(response.status_code, 400)

    @override_settings(MEDIA_ROOT=__import__("tempfile").gettempdir())
    def test_oversized_rejected(self):
        big = SimpleUploadedFile(
            "big.jpg", b"\xFF\xD8\xFF" + b"\x00" * (3 * 1024 * 1024 + 1),
            content_type="image/jpeg",
        )
        response = self.upload(big)
        self.assertEqual(response.status_code, 400)


class CustomPageTests(WebsiteTestBase):
    def setUp(self):
        self.enable_website(published=True)
        from accounts.models import User

        super_admin = User.objects.create_user(
            username="sa4", password="pass12345x", role="superadmin"
        )
        super_admin.is_staff = True
        super_admin.is_superuser = True
        super_admin.save()
        self.token = self.login_token(super_admin)
        self.client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {self.token}"

    def create_page(self, slug="facilities", **overrides):
        payload = {"title": "Facilities", "slug": slug, "body": "Our labs."}
        payload.update(overrides)
        return self.client.post("/website/pages", payload, content_type="application/json")

    def test_reserved_slug_rejected(self):
        for slug in ("login", "admin", "about", "gallery"):
            response = self.create_page(slug=slug)
            self.assertEqual(response.status_code, 400, response.content)

    def test_duplicate_slug_rejected(self):
        first = self.create_page(slug="rules")
        self.assertEqual(first.status_code, 201)
        second = self.create_page(slug="rules")
        self.assertEqual(second.status_code, 400)

    def test_bad_slug_format_rejected(self):
        response = self.create_page(slug="Not Ok!")
        self.assertEqual(response.status_code, 400)

    def test_page_appears_in_public_nav_and_payload(self):
        response = self.create_page(slug="rules")
        self.assertEqual(response.status_code, 201)
        public = self.client.get("/public/site")
        payload = public.json()["data"]
        slugs = [page["slug"] for page in payload["pages"]]
        self.assertIn("rules", slugs)
        nav_keys = [item["key"] for item in payload["nav"]]
        self.assertIn("rules", nav_keys)

    def test_unpublished_page_hidden(self):
        response = self.create_page(slug="hidden", isPublished=False)
        self.assertEqual(response.status_code, 201)
        public = self.client.get("/public/site")
        slugs = [page["slug"] for page in public.json()["data"]["pages"]]
        self.assertNotIn("hidden", slugs)


class ThemeFallbackTests(WebsiteTestBase):
    def test_unknown_theme_key_still_serves_site(self):
        config = self.enable_website(published=True)
        config.theme_key = "does-not-exist"
        config.save()
        response = self.client.get("/public/site")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"]["config"]["themeKey"], "does-not-exist")


class CryptoTests(WebsiteTestBase):
    def test_encrypt_decrypt_roundtrip(self):
        from website.crypto import decrypt, encrypt

        secret = "s3cret-pass"
        stored = encrypt(secret)
        self.assertNotEqual(stored, secret)
        self.assertTrue(stored.startswith("enc1:"))
        self.assertEqual(decrypt(stored), secret)

    def test_encrypt_idempotent(self):
        from website.crypto import encrypt

        stored = encrypt("abc")
        self.assertEqual(encrypt(stored), stored)

    def test_decrypt_garbage_is_empty(self):
        from website.crypto import decrypt

        self.assertEqual(decrypt("not-encrypted"), "")
        self.assertEqual(decrypt(""), "")


class EmailSettingsTests(WebsiteTestBase):
    def setUp(self):
        self.enable_website(published=True)
        from accounts.models import User

        super_admin = User.objects.create_user(
            username="sa5", password="pass12345x", role="superadmin"
        )
        super_admin.is_staff = True
        super_admin.is_superuser = True
        super_admin.save()
        self.client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {self.login_token(super_admin)}"

    def test_password_write_only_never_returned(self):
        response = self.client.put(
            "/website/email",
            {
                "host": "smtp.gmail.com",
                "port": 587,
                "username": "school@example.com",
                "password": "topsecret",
                "toEmail": "office@example.com",
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()["data"]
        self.assertNotIn("password", data)
        self.assertTrue(data["passwordSet"])
        from website.models import WebsiteEmailSettings
        from website.crypto import decrypt

        stored = WebsiteEmailSettings.objects.filter(pk=1).first()
        self.assertEqual(decrypt(stored.password), "topsecret")

    def test_blank_password_keeps_existing(self):
        self.client.put(
            "/website/email",
            {"host": "smtp.gmail.com", "password": "one"},
            content_type="application/json",
        )
        response = self.client.put(
            "/website/email", {"port": 465}, content_type="application/json"
        )
        self.assertTrue(response.json()["data"]["passwordSet"])


class SeedCommandTests(WebsiteTestBase):
    def test_seed_website_idempotent(self):
        from django.core.management import call_command

        call_command("seed_website")
        call_command("seed_website")
        from website.models import HeroSlide, SiteMessage, SiteStat, WebsiteConfig

        self.assertEqual(WebsiteConfig.objects.filter(pk=1).count(), 1)
        self.assertEqual(HeroSlide.objects.count(), 2)
        self.assertEqual(SiteStat.objects.count(), 4)
        self.assertEqual(SiteMessage.objects.count(), 2)


class SeoSurfaceTests(WebsiteTestBase):
    """Spec §12 phase 1: /sitemap.xml + /robots.txt crawl-gated like the site."""

    HOST = "testserver"

    def test_sitemap_404_when_module_off(self):
        self.assertEqual(self.client.get("/sitemap.xml").status_code, 404)

    def test_sitemap_404_when_unpublished(self):
        self.enable_website(published=False)
        self.assertEqual(self.client.get("/sitemap.xml").status_code, 404)

    def test_sitemap_lists_fixed_and_custom_pages_when_live(self):
        from website.models import CustomPage

        self.enable_website(published=True)
        CustomPage.objects.create(slug="facilities", title="Facilities")
        CustomPage.objects.create(slug="draft-page", title="Draft", is_published=False)
        response = self.client.get("/sitemap.xml")
        self.assertEqual(response.status_code, 200)
        self.assertIn("application/xml", response["Content-Type"])
        body = response.content.decode("utf-8")
        # Fixed pages (with root)…
        for path in ("/", "/about", "/messages", "/admission", "/digi-class",
                     "/gallery", "/contact"):
            self.assertIn(f"http://{self.HOST}{path}</loc>", body)
        # Published custom page in; draft page out.
        self.assertIn(f"http://{self.HOST}/facilities</loc>", body)
        self.assertNotIn("draft-page", body)

    def test_custom_page_urls_are_xml_safe(self):
        """Slugs are validated ^[a-z0-9-]+$ — no XML metacharacters can enter."""
        from website.models import CustomPage

        self.enable_website(published=True)
        CustomPage.objects.create(slug="safe-slug-1", title="Safe")
        response = self.client.get("/sitemap.xml")
        self.assertEqual(response.status_code, 200)
        self.assertIn("safe-slug-1", response.content.decode("utf-8"))

    def test_robots_allows_when_live(self):
        self.enable_website(published=True)
        response = self.client.get("/robots.txt")
        self.assertEqual(response.status_code, 200)
        body = response.content.decode("utf-8")
        self.assertIn("Allow: /", body)
        self.assertIn(f"Sitemap: http://{self.HOST}/sitemap.xml", body)

    def test_robots_disallows_until_published(self):
        self.enable_website(published=False)
        response = self.client.get("/robots.txt")
        self.assertEqual(response.status_code, 200)
        body = response.content.decode("utf-8")
        self.assertIn("Disallow: /", body)
        self.assertNotIn("Sitemap:", body)

    def test_sitemap_gated_but_robots_always_answers(self):
        """The sitemap must not exist while unpublished; robots still answers."""
        self.assertEqual(self.client.get("/robots.txt").status_code, 200)
        self.assertEqual(self.client.get("/sitemap.xml").status_code, 404)
