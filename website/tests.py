"""Website module tests (spec §14).

Run: python manage.py test website — uses sqlite when DB_ENGINE=sqlite.
"""

import base64
import io
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, SimpleTestCase, TestCase, override_settings


def fake_image(name="slide.jpg", size=1024):
    # A minimal valid JPEG header (magic bytes) padded to `size`.
    data = b"\xFF\xD8\xFF" + b"\x00" * (128) + b"\xd9"
    return SimpleUploadedFile(name, data, content_type="image/jpeg")


def fake_png_ex(name="photo.png"):
    return SimpleUploadedFile(name, b"\x89PNG\r\n\x1a\n" + b"\x00" * 64, content_type="image/png")


def fake_exe_jpg(name="evil.jpg"):
    # .jpg extension but wrong magic bytes — must be rejected.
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
        config.hidden_nav_keys = ["digital-class"]
        config.save()
        response = self.client.get("/public/site")
        nav = [item["key"] for item in response.json()["data"]["nav"]]
        self.assertIn("about", nav)
        self.assertNotIn("digital-class", nav)


class NavNestingTests(WebsiteTestBase):
    """Parent/child menu nesting configured from the admin panel."""

    def setUp(self):
        self.config = self.enable_website(published=True)
        from accounts.models import User

        self.super_admin = User.objects.create_user(
            username="sa_nav", password="pass12345x", role="superadmin"
        )
        self.super_admin.is_staff = True
        self.super_admin.is_superuser = True
        self.super_admin.save()
        self.token = self.login_token(self.super_admin)

    def put(self, payload):
        return Client().put(
            "/website/config",
            payload,
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.token}",
        )

    def public_nav(self):
        response = Client().get("/public/site")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["data"]["nav"]

    def test_nesting_moves_items_under_parent(self):
        response = self.put({"navNesting": {"committee": "about", "messages": "about"}})
        self.assertEqual(response.status_code, 200, response.content)
        self.config.refresh_from_db()
        self.assertEqual(
            self.config.nav_nesting, {"committee": "about", "messages": "about"}
        )
        nav = self.public_nav()
        keys = [item["key"] for item in nav]
        self.assertNotIn("committee", keys)
        self.assertNotIn("messages", keys)
        about = next(item for item in nav if item["key"] == "about")
        self.assertEqual(
            [child["key"] for child in about["children"]], ["committee", "messages"]
        )
        self.assertEqual(about["children"][0]["path"], "/managing-committee")

    def test_payload_config_exposes_nesting(self):
        self.put({"navNesting": {"committee": "about"}})
        response = Client().get("/public/site")
        config = response.json()["data"]["config"]
        self.assertEqual(config["navNesting"], {"committee": "about"})

    def test_unknown_or_self_parent_rejected(self):
        for bad in (
            {"committee": "does-not-exist"},
            {"committee": "committee"},
            {"nope": "about"},
        ):
            response = self.put({"navNesting": bad})
            self.assertEqual(response.status_code, 400, bad)
            self.config.refresh_from_db()
            self.assertEqual(self.config.nav_nesting, {})

    def test_two_levels_rejected(self):
        response = self.put(
            {"navNesting": {"committee": "about", "messages": "committee"}}
        )
        self.assertEqual(response.status_code, 400, response.content)

    def test_hidden_items_cannot_be_nested(self):
        response = self.put(
            {"hiddenNavKeys": ["messages"], "navNesting": {"messages": "about"}}
        )
        self.assertEqual(response.status_code, 400, response.content)

    def test_hidden_parent_promotes_child_to_top_level(self):
        self.put({"navNesting": {"committee": "about"}})
        # Data written directly (e.g. an older row) must still render a
        # reachable nav: the child falls back to the top level.
        self.config.refresh_from_db()
        self.config.hidden_nav_keys = ["about"]
        self.config.save()
        nav = self.public_nav()
        keys = [item["key"] for item in nav]
        self.assertIn("committee", keys)
        self.assertNotIn("about", keys)

    def test_custom_page_can_be_nested_and_hidden(self):
        from .models import CustomPage

        CustomPage.objects.create(slug="facilities", title="Facilities", show_in_nav=True)
        response = self.put({"navNesting": {"facilities": "about"}})
        self.assertEqual(response.status_code, 200, response.content)
        about = next(item for item in self.public_nav() if item["key"] == "about")
        self.assertEqual([child["key"] for child in about["children"]], ["facilities"])

        response = self.put({"hiddenNavKeys": ["facilities"]})
        self.assertEqual(response.status_code, 200, response.content)
        self.config.refresh_from_db()
        self.assertEqual(self.config.hidden_nav_keys, ["facilities"])

    def test_etag_rotates_on_nesting_change(self):
        first = Client().get("/public/site")
        etag = first["ETag"]
        self.put({"navNesting": {"committee": "about"}})
        second = Client().get("/public/site", HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(second.status_code, 200)


class FooterSectionsTests(WebsiteTestBase):
    """Footer column visibility toggles (Footer tab)."""

    def setUp(self):
        self.config = self.enable_website(published=True)
        from accounts.models import User

        self.super_admin = User.objects.create_user(
            username="sa_footer", password="pass12345x", role="superadmin"
        )
        self.super_admin.is_staff = True
        self.super_admin.is_superuser = True
        self.super_admin.save()
        self.token = self.login_token(self.super_admin)

    def put(self, payload):
        return Client().put(
            "/website/config",
            payload,
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.token}",
        )

    def test_defaults_all_visible(self):
        response = Client().get("/public/site")
        config = response.json()["data"]["config"]
        self.assertEqual(
            config["footerSections"],
            {"quickLinks": True, "campuses": True, "contact": True, "socials": True},
        )

    def test_toggle_round_trips_to_public_payload(self):
        response = self.put({"footerSections": {"campuses": False}})
        self.assertEqual(response.status_code, 200, response.content)
        self.config.refresh_from_db()
        self.assertFalse(self.config.footer_sections["campuses"])
        self.assertTrue(self.config.footer_sections["quickLinks"])
        public = Client().get("/public/site").json()["data"]["config"]
        self.assertFalse(public["footerSections"]["campuses"])
        self.assertTrue(public["footerSections"]["contact"])

    def test_rejects_non_object(self):
        response = self.put({"footerSections": "campuses"})
        self.assertEqual(response.status_code, 400, response.content)


class FooterLogoTests(WebsiteTestBase):
    """Shared navbar logo vs footer-only logo (Footer tab)."""

    def setUp(self):
        self.config = self.enable_website(published=True)
        self.config.logo = "branding/nav.png"
        self.config.logo_full = "branding/nav-full.png"
        self.config.save()
        from accounts.models import User

        self.super_admin = User.objects.create_user(
            username="sa_logo", password="pass12345x", role="superadmin"
        )
        self.super_admin.is_staff = True
        self.super_admin.is_superuser = True
        self.super_admin.save()
        self.token = self.login_token(self.super_admin)

    def put(self, payload):
        return Client().put(
            "/website/config",
            payload,
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.token}",
        )

    def public_config(self):
        response = Client().get("/public/site")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["data"]["config"]

    def test_shared_logo_by_default(self):
        config = self.public_config()
        self.assertFalse(config["useSeparateFooterLogo"])
        self.assertEqual(config["logoUrl"], "/media/branding/nav.png")
        self.assertEqual(config["footerLogoUrl"], "/media/branding/nav.png")

    def test_separate_logo_served_when_enabled(self):
        response = self.put(
            {
                "useSeparateFooterLogo": True,
                "footerLogo": "branding/foot.png",
                "footerLogoFull": "branding/foot-full.png",
            }
        )
        self.assertEqual(response.status_code, 200, response.content)
        config = self.public_config()
        self.assertTrue(config["useSeparateFooterLogo"])
        # Navbar keeps the shared pair; the footer gets its own.
        self.assertEqual(config["logoUrl"], "/media/branding/nav.png")
        self.assertEqual(config["footerLogoUrl"], "/media/branding/foot.png")
        self.assertEqual(config["footerLogoFullUrl"], "/media/branding/foot-full.png")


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

    def test_admin_cannot_touch_control_endpoints(self):
        """Two-role CMS layout split: theme/branding (config), the home layout,
        hero slides and pages stay super-admin only — the institute admin's
        content rights (/website/notices etc.) must not leak onto controls."""
        client = Client()
        kwargs = {"HTTP_AUTHORIZATION": f"Bearer {self.login_token(self.admin)}"}
        for path, method, payload in (
            ("/website/config", "put", {"siteTitle": "Own the theme"}),
            ("/website/home", "put", {"heroMode": "slides"}),
            ("/website/slides", "post", {"title": "Hero"}),
            ("/website/pages", "post", {"title": "Fan page", "slug": "fan-page"}),
            ("/website/email", "put", {"host": "smtp.example.com"}),
        ):
            response = getattr(client, method)(
                path, payload, content_type="application/json", **kwargs
            )
            self.assertEqual(response.status_code, 403, path)

    def test_management_read_requires_auth(self):
        response = self.client.get("/website/config")
        self.assertEqual(response.status_code, 401)


class BrandingConfigTests(WebsiteTestBase):
    """Two logo types: an icon-only mark or a full lockup image."""

    def setUp(self):
        self.config = self.enable_website(published=True)
        from accounts.models import User

        self.super_admin = User.objects.create_user(
            username="sa_brand", password="pass12345x", role="superadmin"
        )
        self.super_admin.is_staff = True
        self.super_admin.is_superuser = True
        self.super_admin.save()
        self.token = self.login_token(self.super_admin)

    def put(self, payload):
        return Client().put(
            "/website/config",
            payload,
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.token}",
        )

    def test_full_logo_and_mode_accepted(self):
        response = self.put(
            {"logo": "website/icon.png", "logoFull": "website/lockup.png", "logoMode": "full"}
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.config.refresh_from_db()
        self.assertEqual(self.config.logo, "website/icon.png")
        self.assertEqual(self.config.logo_full, "website/lockup.png")
        self.assertEqual(self.config.logo_mode, "full")

    def test_public_payload_exposes_branding(self):
        self.put({"logoFull": "website/lockup.png", "logoMode": "full"})
        response = Client().get("/public/site", HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        config = response.json()["data"]["config"]
        self.assertEqual(config["logoMode"], "full")
        self.assertIn("lockup.png", config["logoFullUrl"])

    def test_unknown_logo_mode_rejected(self):
        response = self.put({"logoMode": "banner"})
        self.assertEqual(response.status_code, 400, response.content)
        self.config.refresh_from_db()
        self.assertEqual(self.config.logo_mode, "icon")


class HeroModeTests(WebsiteTestBase):
    """Home hero: rotating slider or a single static image."""

    def setUp(self):
        self.enable_website(published=True)
        from accounts.models import User

        self.super_admin = User.objects.create_user(
            username="sa_hero", password="pass12345x", role="superadmin"
        )
        self.super_admin.is_staff = True
        self.super_admin.is_superuser = True
        self.super_admin.save()
        self.token = self.login_token(self.super_admin)

    def put(self, payload):
        return Client().put(
            "/website/home",
            payload,
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.token}",
        )

    def test_default_is_slider(self):
        response = self.put({})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["data"]["heroMode"], "slider")

    def test_single_mode_saved_and_exposed(self):
        response = self.put({"heroMode": "single"})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["data"]["heroMode"], "single")

        from website.models import HomeContent

        self.assertEqual(HomeContent.objects.get(pk=1).hero_mode, "single")

        public = Client().get("/public/site", HTTP_ACCEPT="application/json")
        self.assertEqual(public.status_code, 200, public.content)
        self.assertEqual(public.json()["data"]["home"]["heroMode"], "single")

    def test_unknown_mode_rejected(self):
        response = self.put({"heroMode": "carousel"})
        self.assertEqual(response.status_code, 400, response.content)

        from website.models import HomeContent

        home = HomeContent.objects.filter(pk=1).first()
        self.assertTrue(home is None or home.hero_mode == "slider")

    def test_home_sections_default_on(self):
        response = self.put({})
        self.assertEqual(response.status_code, 200, response.content)
        sections = response.json()["data"]["sections"]
        self.assertEqual(
            set(sections),
            {
                "hero", "admission", "stats", "about", "messages", "features",
                "noticeBoard", "testimonials", "campuses", "maps", "gallery",
                "faq", "cta",
            },
        )
        self.assertTrue(all(sections.values()))

    def test_home_sections_toggle_and_reach_public_payload(self):
        response = self.put({"sections": {"hero": False, "gallery": False}})
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()["data"]["sections"]
        self.assertFalse(data["hero"])
        self.assertFalse(data["gallery"])
        self.assertTrue(data["stats"])

        from website.models import HomeContent

        home = HomeContent.objects.get(pk=1)
        self.assertFalse(home.show_hero)
        self.assertFalse(home.show_gallery)

        public = Client().get("/public/site", HTTP_ACCEPT="application/json")
        self.assertEqual(public.status_code, 200, public.content)
        public_sections = public.json()["data"]["home"]["sections"]
        self.assertFalse(public_sections["hero"])
        self.assertFalse(public_sections["gallery"])
        self.assertTrue(public_sections["cta"])

        # Toggling back restores the section without touching the content.
        response = self.put({"sections": {"hero": True}})
        self.assertTrue(response.json()["data"]["sections"]["hero"])

    def test_home_sections_ignores_unknown_keys(self):
        response = self.put({"sections": {"sidebar": False, "stats": False}})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertNotIn("sidebar", response.json()["data"]["sections"])
        self.assertFalse(response.json()["data"]["sections"]["stats"])

    def test_home_sections_rejects_non_object(self):
        response = self.put({"sections": ["hero"]})
        self.assertEqual(response.status_code, 400, response.content)

    def test_home_map_uses_selected_campus(self):
        from website.models import Campus

        campus = Campus.objects.create(
            name="Uttara Campus",
            address="House 41, Road No 5, Sector 13, Uttara, Dhaka",
            map_url="https://maps.google.com/?q=Uttara",
        )
        response = self.put({"mapCampusId": campus.pk, "mapHeading": "Find us"})
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()["data"]
        self.assertEqual(data["mapCampusId"], campus.pk)
        self.assertEqual(data["mapHeading"], "Find us")

        public = Client().get("/public/site", HTTP_ACCEPT="application/json")
        self.assertEqual(public.status_code, 200, public.content)
        block = public.json()["data"]["home"]["map"]
        self.assertEqual(block["campusName"], "Uttara Campus")
        self.assertEqual(block["heading"], "Find us")
        self.assertEqual(block["mapUrl"], "https://maps.google.com/?q=Uttara")
        # The campus map link wins over the geocoded address.
        self.assertEqual(
            block["embedSrc"], "https://maps.google.com/maps?q=Uttara&output=embed"
        )

    def test_home_map_custom_embed_wins_over_campus(self):
        from website.models import Campus

        campus = Campus.objects.create(name="City Campus", address="Dhanmondi, Dhaka")
        payload = {
            "mapCampusId": campus.pk,
            "mapEmbed": (
                '<iframe src="https://www.google.com/maps/embed?pb=abc123" '
                'width="600" height="450"></iframe>'
            ),
        }
        response = self.put(payload)
        self.assertEqual(response.status_code, 200, response.content)

        public = Client().get("/public/site", HTTP_ACCEPT="application/json")
        block = public.json()["data"]["home"]["map"]
        self.assertEqual(block["embedSrc"], "https://www.google.com/maps/embed?pb=abc123")

    def test_campus_share_link_resolves_and_feeds_home_map(self):
        response = Client().post(
            "/website/campuses",
            {
                "name": "Uttara Campus",
                "address": "House 41, Road No 5, Uttara, Dhaka",
                "mapUrl": (
                    "https://www.google.com/maps/place/MA+HAAD/"
                    "@23.8697714,90.3852616,17z"
                ),
            },
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.token}",
        )
        self.assertEqual(response.status_code, 201, response.content)
        campus = response.json()["data"]
        self.assertIn("q=23.8697714,90.3852616", campus["mapEmbedSrc"])

        self.put({"mapCampusId": campus["id"]})
        public = Client().get("/public/site", HTTP_ACCEPT="application/json")
        block = public.json()["data"]["home"]["map"]
        self.assertEqual(block["embedSrc"], campus["mapEmbedSrc"])
        self.assertEqual(block["campusName"], "Uttara Campus")

    def test_home_map_rejects_scripts_and_clears_campus(self):
        from website.models import Campus

        campus = Campus.objects.create(name="Temp Campus", address="Dhaka")
        self.put({"mapCampusId": campus.pk, "mapEmbed": "<script>alert(1)</script>"})
        response = self.put({"mapCampusId": None})

        from website.models import HomeContent

        home = HomeContent.objects.get(pk=1)
        self.assertIsNone(home.map_campus)
        self.assertEqual(home.map_embed, "")  # script payload was dropped
        self.assertIsNone(response.json()["data"]["mapCampusId"])

    def test_home_map_section_toggle_reaches_public(self):
        response = self.put({"sections": {"maps": False}})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(response.json()["data"]["sections"]["maps"])

        public = Client().get("/public/site", HTTP_ACCEPT="application/json")
        self.assertFalse(public.json()["data"]["home"]["sections"]["maps"])

    def test_public_slides_only_active_in_order(self):
        """Single-image mode takes slides[0] — the first *active* slide by order."""
        from website.models import HeroSlide

        HeroSlide.objects.create(title="Second", sort_order=2, is_active=True)
        HeroSlide.objects.create(title="Hidden", sort_order=0, is_active=False)
        HeroSlide.objects.create(title="First", sort_order=1, is_active=True)

        public = Client().get("/public/site", HTTP_ACCEPT="application/json")
        self.assertEqual(public.status_code, 200, public.content)
        titles = [slide["title"] for slide in public.json()["data"]["home"]["slides"]]
        self.assertEqual(titles, ["First", "Second"])

    def test_slide_accepts_image_path_round_trip(self):
        """Admin rows expose `imagePath`; writing that field back must persist."""
        from website.models import HeroSlide

        slide = HeroSlide.objects.create(title="With image")
        response = Client().patch(
            f"/website/slides/{slide.pk}",
            {"imagePath": "photos/website/hero.jpg"},
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.token}",
        )
        self.assertEqual(response.status_code, 200, response.content)
        slide.refresh_from_db()
        self.assertEqual(slide.image, "photos/website/hero.jpg")
        self.assertEqual(response.json()["data"]["imagePath"], "photos/website/hero.jpg")

    def test_hero_interval_defaults_clamps_and_reaches_public(self):
        response = self.put({})
        self.assertEqual(response.json()["data"]["heroInterval"], 6)

        response = self.put({"heroInterval": 99})
        self.assertEqual(response.json()["data"]["heroInterval"], 20)

        response = self.put({"heroInterval": 1})
        self.assertEqual(response.json()["data"]["heroInterval"], 2)

        response = self.put({"heroInterval": 9})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["data"]["heroInterval"], 9)

        public = Client().get("/public/site", HTTP_ACCEPT="application/json")
        self.assertEqual(public.status_code, 200, public.content)
        self.assertEqual(public.json()["data"]["home"]["heroInterval"], 9)

    def test_about_cta_url_saved_and_reaches_public(self):
        """The about teaser's "read more" target is editable; blank → /about."""
        public = Client().get("/public/site", HTTP_ACCEPT="application/json")
        self.assertEqual(public.json()["data"]["home"]["aboutTeaser"]["ctaUrl"], "/about")

        response = self.put({"aboutCtaLabel": "Read more", "aboutCtaUrl": "/admission"})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["data"]["aboutCtaUrl"], "/admission")

        from website.models import HomeContent

        self.assertEqual(HomeContent.objects.get(pk=1).about_cta_url, "/admission")

        public = Client().get("/public/site", HTTP_ACCEPT="application/json")
        teaser = public.json()["data"]["home"]["aboutTeaser"]
        self.assertEqual(teaser["ctaLabel"], "Read more")
        self.assertEqual(teaser["ctaUrl"], "/admission")

        self.put({"aboutCtaUrl": ""})
        public = Client().get("/public/site", HTTP_ACCEPT="application/json")
        self.assertEqual(public.json()["data"]["home"]["aboutTeaser"]["ctaUrl"], "/about")

    def test_message_teaser_role_cta_and_fallbacks(self):
        """The home teaser is fully driven by Home Content + the message rows."""
        from website.models import SiteMessage

        SiteMessage.objects.create(
            role="chairperson", name="Chair One", designation="Chairperson", body="Chair body"
        )
        SiteMessage.objects.create(
            role="principal", name="Prin One", designation="Principal", body="Principal body"
        )

        # Auto: principal first, with the default heading and CTA.
        public = Client().get("/public/site", HTTP_ACCEPT="application/json")
        teaser = public.json()["data"]["home"]["messageTeaser"]
        self.assertEqual(teaser["name"], "Prin One")
        self.assertEqual(teaser["heading"], "Message from our Principal")
        self.assertEqual(teaser["ctaLabel"], "Read full message")
        self.assertEqual(teaser["ctaUrl"], "/messages")

        # Pinning the chairperson and overriding the copy.
        response = self.put(
            {
                "messageTeaserRole": "chairperson",
                "messageTeaserHeading": "A word from our chair",
                "messageTeaserCtaLabel": "Read the full letter",
                "messageTeaserCtaUrl": "/messages#chair",
            }
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["data"]["messageTeaserRole"], "chairperson")

        public = Client().get("/public/site", HTTP_ACCEPT="application/json")
        teaser = public.json()["data"]["home"]["messageTeaser"]
        self.assertEqual(teaser["name"], "Chair One")
        self.assertEqual(teaser["heading"], "A word from our chair")
        self.assertEqual(teaser["ctaLabel"], "Read the full letter")
        self.assertEqual(teaser["ctaUrl"], "/messages#chair")

        # A pinned but inactive message falls back instead of hiding the block.
        SiteMessage.objects.filter(role="chairperson").update(is_active=False)
        public = Client().get("/public/site", HTTP_ACCEPT="application/json")
        self.assertEqual(public.json()["data"]["home"]["messageTeaser"]["name"], "Prin One")

    def test_message_teaser_role_rejects_unknown(self):
        response = self.put({"messageTeaserRole": "director"})
        self.assertEqual(response.status_code, 400, response.content)

    def test_stats_heading_and_body_saved_and_reach_public(self):
        response = self.put({"statsHeading": "School at a glance", "statsBody": "A quick look."})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["data"]["statsHeading"], "School at a glance")
        self.assertEqual(response.json()["data"]["statsBody"], "A quick look.")

        from website.models import HomeContent

        home = HomeContent.objects.get(pk=1)
        self.assertEqual(home.stats_heading, "School at a glance")
        self.assertEqual(home.stats_body, "A quick look.")

        public = Client().get("/public/site", HTTP_ACCEPT="application/json")
        data = public.json()["data"]["home"]
        self.assertEqual(data["statsHeading"], "School at a glance")
        self.assertEqual(data["statsBody"], "A quick look.")

    def test_home_section_order_defaults_and_round_trips(self):
        canonical = [
            "hero", "admission", "stats", "about", "features", "noticeBoard",
            "messages", "campuses", "maps", "gallery", "testimonials", "faq", "cta",
        ]
        response = self.put({})
        self.assertEqual(response.json()["data"]["sectionOrder"], canonical)

        # Drag CTA above stats: hero stays first, unknown keys are ignored.
        response = self.put(
            {
                "sectionOrder": [
                    "cta", "hero", "stats", "about", "messages",
                    "campuses", "maps", "gallery", "bogus",
                ]
            }
        )
        self.assertEqual(response.status_code, 200, response.content)
        order = response.json()["data"]["sectionOrder"]
        self.assertEqual(order[0], "hero")
        self.assertEqual(order[1], "cta")
        self.assertEqual(order[2], "stats")
        self.assertNotIn("bogus", order)
        self.assertEqual(set(order), set(canonical))

        public = Client().get("/public/site", HTTP_ACCEPT="application/json")
        self.assertEqual(public.json()["data"]["home"]["sectionOrder"], order)

    def test_home_section_order_rejects_non_list(self):
        response = self.put({"sectionOrder": "cta,stats"})
        self.assertEqual(response.status_code, 400, response.content)


class ContentSectionsTests(WebsiteTestBase):
    """Admission spotlight, notice board, features, testimonials and FAQ."""

    def setUp(self):
        self.enable_website(published=True)
        from accounts.models import User

        self.super_admin = User.objects.create_user(
            username="sa_sections", password="pass12345x", role="superadmin"
        )
        self.super_admin.is_staff = True
        self.super_admin.is_superuser = True
        self.super_admin.save()
        self.token = self.login_token(self.super_admin)

    def auth(self):
        return {"HTTP_AUTHORIZATION": f"Bearer {self.token}"}

    def post(self, path, payload):
        return Client().post(
            path, payload, content_type="application/json", **self.auth()
        )

    def patch(self, path, payload):
        return Client().patch(
            path, payload, content_type="application/json", **self.auth()
        )

    def test_notice_board_reads_site_news_events(self):
        from datetime import date, timedelta

        from .models import SiteNewsEvent
        from website.models import WebsiteConfig

        today = date.today()
        sports = SiteNewsEvent.objects.create(
            title="Annual sports day",
            description="All parents are invited.",
            event_date=today + timedelta(days=10),
            type=SiteNewsEvent.Kind.EVENT,
            location="Main field",
            is_published=True,
        )
        SiteNewsEvent.objects.create(
            title="Guardian meeting",
            event_date=today + timedelta(days=5),
            type=SiteNewsEvent.Kind.MEETING,
            is_published=True,
        )
        SiteNewsEvent.objects.create(
            title="Past circular",
            event_date=today - timedelta(days=2),
            type=SiteNewsEvent.Kind.NOTICE,
            is_published=True,
        )
        # None of these may reach the public board.
        SiteNewsEvent.objects.create(
            title="Unpublished draft",
            event_date=today,
            type=SiteNewsEvent.Kind.NOTICE,
        )

        public = Client().get("/public/site", HTTP_ACCEPT="application/json")
        self.assertEqual(public.status_code, 200, public.content)
        board = public.json()["data"]["boardNotices"]
        self.assertEqual(
            {row["title"] for row in board},
            {"Annual sports day", "Guardian meeting", "Past circular"},
        )
        row = next(item for item in board if item["id"] == sports.pk)
        self.assertEqual(row["kind"], "event")
        self.assertEqual(row["kindLabel"], "Event")
        self.assertEqual(row["location"], "Main field")
        self.assertEqual(row["audience"], "public")
        self.assertEqual(row["url"], f"/notices#notice-{sports.pk}")
        self.assertTrue(row["isUpcoming"])

        # The home board splits into latest notices + upcoming events.
        home_board = public.json()["data"]["home"]["noticeBoard"]
        self.assertEqual(
            [item["title"] for item in home_board["events"]],
            ["Guardian meeting", "Annual sports day"],
        )
        self.assertEqual(
            [item["title"] for item in home_board["notices"]], ["Past circular"]
        )

        # Dedicated public endpoint mirrors the same rows and filters.
        events = Client().get("/public/events?type=event&upcoming=1")
        self.assertEqual(events.status_code, 200, events.content)
        self.assertEqual(
            [item["title"] for item in events.json()["data"]],
            ["Annual sports day"],
        )
        bad_kind = Client().get("/public/events?type=gossip")
        self.assertEqual(bad_kind.status_code, 400, bad_kind.content)

        # Super-admin CRUD bumps the content version so ETags rotate.
        version_before = WebsiteConfig.objects.get(pk=1).content_version
        created = self.post(
            "/website/news-events",
            {"title": "Science fair", "eventDate": today.isoformat(), "type": "event"},
        )
        self.assertEqual(created.status_code, 201, created.content)
        cfg = WebsiteConfig.objects.get(pk=1)
        self.assertEqual(cfg.content_version, (version_before or 0) + 1)
        updated = self.patch(
            f"/website/news-events/{created.json()['data']['id']}",
            {"isPublished": True},
        )
        self.assertEqual(updated.status_code, 200, updated.content)
        self.assertTrue(updated.json()["data"]["isPublished"])

    def test_public_site_etag_changes_when_board_changes(self):
        from datetime import date

        from .models import SiteNewsEvent

        first = Client().get("/public/site", HTTP_ACCEPT="application/json")
        etag = first["ETag"]
        SiteNewsEvent.objects.create(
            title="Half-yearly exam routine",
            event_date=date.today(),
            type=SiteNewsEvent.Kind.EXAM,
            is_published=True,
        )
        second = Client().get(
            "/public/site",
            HTTP_ACCEPT="application/json",
            HTTP_IF_NONE_MATCH=etag,
        )
        self.assertEqual(second.status_code, 200, second.content)
        self.assertNotEqual(second["ETag"], etag)

    def test_features_testimonials_faq_crud(self):
        feature = self.post(
            "/website/features",
            {"icon": "★", "title": "Qualified teachers", "body": "Experienced faculty."},
        )
        self.assertEqual(feature.status_code, 201, feature.content)
        testimonial = self.post(
            "/website/testimonials",
            {"quote": "A caring school.", "name": "A parent", "role": "Parent"},
        )
        self.assertEqual(testimonial.status_code, 201, testimonial.content)
        faq = self.post(
            "/website/faq",
            {"question": "How do I apply?", "answer": "Use the admission page."},
        )
        self.assertEqual(faq.status_code, 201, faq.content)

        public = Client().get("/public/site", HTTP_ACCEPT="application/json")
        data = public.json()["data"]
        self.assertEqual(data["home"]["features"]["items"][0]["title"], "Qualified teachers")
        self.assertEqual(data["home"]["testimonials"]["items"][0]["name"], "A parent")
        self.assertEqual(data["home"]["faq"]["items"][0]["question"], "How do I apply?")

        feature_id = feature.json()["data"]["id"]
        updated = self.patch(
            f"/website/features/{feature_id}", {"title": "Expert teachers"}
        )
        self.assertEqual(updated.status_code, 200, updated.content)
        self.assertEqual(updated.json()["data"]["title"], "Expert teachers")

        testimonial_id = testimonial.json()["data"]["id"]
        deleted = self.client.delete(
            f"/website/testimonials/{testimonial_id}", **self.auth()
        )
        self.assertEqual(deleted.status_code, 200, deleted.content)

        faq_id = faq.json()["data"]["id"]
        deleted = self.client.delete(f"/website/faq/{faq_id}", **self.auth())
        self.assertEqual(deleted.status_code, 200, deleted.content)

    def test_home_texts_flags_and_public_payload(self):
        response = self.client.put(
            "/website/home",
            {
                "admissionHeading": "Admission 2026",
                "admissionBody": "Join our family.",
                "featuresHeading": "Why choose us",
                "featuresBody": "Five reasons.",
                "noticeBoardHeading": "Notice board",
                "noticeBoardBody": "Latest updates.",
                "noticeBoardLimit": 3,
                "testimonialsHeading": "What parents say",
                "testimonialsBody": "Real voices.",
                "faqHeading": "Questions",
                "faqBody": "Answers.",
                "sections": {"admission": False, "features": False},
            },
            content_type="application/json",
            **self.auth(),
        )
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()["data"]
        self.assertEqual(data["admissionHeading"], "Admission 2026")
        self.assertEqual(data["noticeBoardLimit"], 3)
        self.assertFalse(data["sections"]["admission"])
        self.assertFalse(data["sections"]["features"])
        self.assertTrue(data["sections"]["faq"])

        public = Client().get("/public/site", HTTP_ACCEPT="application/json")
        home = public.json()["data"]["home"]
        self.assertEqual(home["admissionSpotlight"]["heading"], "Admission 2026")
        self.assertEqual(home["features"]["heading"], "Why choose us")
        self.assertEqual(home["noticeBoard"]["limit"], 3)
        self.assertEqual(home["testimonials"]["heading"], "What parents say")
        self.assertEqual(home["faq"]["heading"], "Questions")
        self.assertFalse(home["sections"]["admission"])
        self.assertFalse(home["sections"]["features"])

    def test_admission_spotlight_falls_back_to_admission_content(self):
        from website.models import AdmissionContent

        AdmissionContent.objects.update_or_create(
            pk=1,
            defaults={
                "heading": "Admission open",
                "intro": "Apply today.",
                "requirements": ["Birth certificate", "Photo", "Test", "Interview", "Extra"],
            },
        )
        public = Client().get("/public/site", HTTP_ACCEPT="application/json")
        spotlight = public.json()["data"]["home"]["admissionSpotlight"]
        self.assertEqual(spotlight["heading"], "Admission open")
        self.assertEqual(spotlight["body"], "Apply today.")
        # The home block stays compact: at most four requirement bullets.
        self.assertEqual(len(spotlight["requirements"]), 4)

    def test_notices_nav_and_sitemap(self):
        public = Client().get("/public/site", HTTP_ACCEPT="application/json")
        nav = {item["key"]: item for item in public.json()["data"]["nav"]}
        self.assertIn("notices", nav)
        self.assertEqual(nav["notices"]["path"], "/notices")

        sitemap = self.client.get("/sitemap.xml")
        self.assertEqual(sitemap.status_code, 200)
        self.assertIn("/notices", sitemap.content.decode("utf-8"))

    def test_notices_slug_is_reserved_for_custom_pages(self):
        from website.serializers import validate_slug

        with self.assertRaises(ValueError):
            validate_slug("notices")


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


class DigiClassSectionTests(WebsiteTestBase):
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

    def create_section(self, title="Sports facilities", subtitle="Fields and courts."):
        return self.client.post(
            "/website/digi-class/sections",
            {"title": title, "subtitle": subtitle},
            content_type="application/json",
        )

    def test_default_sections_are_seeded(self):
        payload = self.client.get("/public/site").json()["data"]["digiClass"]
        keys = [section["key"] for section in payload["sections"]]
        self.assertIn("facility", keys)
        self.assertIn("classroom", keys)

    def test_create_section_and_add_item_to_it(self):
        response = self.create_section()
        self.assertEqual(response.status_code, 201, response.content)
        section = response.json()["data"]
        self.assertEqual(section["title"], "Sports facilities")
        self.assertEqual(section["subtitle"], "Fields and courts.")
        self.assertTrue(section["key"])

        item = self.client.post(
            "/website/digi-class/items",
            {"title": "Indoor gym", "group": section["key"], "category": "Sports"},
            content_type="application/json",
        )
        self.assertEqual(item.status_code, 201, item.content)

        payload = self.client.get("/public/site").json()["data"]["digiClass"]
        public_sections = {row["key"]: row for row in payload["sections"]}
        self.assertIn(section["key"], public_sections)
        self.assertEqual(public_sections[section["key"]]["subtitle"], "Fields and courts.")
        groups = [row["group"] for row in payload["items"]]
        self.assertIn(section["key"], groups)

    def test_duplicate_titles_get_unique_keys(self):
        first = self.create_section().json()["data"]
        second = self.create_section().json()["data"]
        self.assertNotEqual(first["key"], second["key"])

    def test_item_order_restarts_inside_each_section(self):
        first = self.create_section("Section A").json()["data"]
        second = self.create_section("Section B").json()["data"]

        def add_item(title, group):
            response = self.client.post(
                "/website/digi-class/items",
                {"title": title, "group": group},
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 201, response.content)

        add_item("A1", first["key"])
        add_item("A2", first["key"])
        add_item("B1", second["key"])

        rows = self.client.get("/website/digi-class/items").json()["data"]
        by_title = {row["title"]: row for row in rows}
        self.assertEqual(by_title["A1"]["sortOrder"], 0)
        self.assertEqual(by_title["A2"]["sortOrder"], 1)
        self.assertEqual(by_title["B1"]["sortOrder"], 0)

    def test_moving_item_appends_it_to_target_section(self):
        first = self.create_section("Section A").json()["data"]
        second = self.create_section("Section B").json()["data"]
        for title, group in (("A1", first["key"]), ("B1", second["key"])):
            self.client.post(
                "/website/digi-class/items",
                {"title": title, "group": group},
                content_type="application/json",
            )

        from website.models import DigiClassItem

        moved = DigiClassItem.objects.get(title="A1")
        response = self.client.patch(
            f"/website/digi-class/items/{moved.pk}",
            {"group": second["key"]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        moved.refresh_from_db()
        self.assertEqual(moved.group, second["key"])
        self.assertEqual(moved.sort_order, 1)

    def test_rename_keeps_items_attached(self):
        section = self.create_section().json()["data"]
        self.client.post(
            "/website/digi-class/items",
            {"title": "Cricket nets", "group": section["key"]},
            content_type="application/json",
        )
        renamed = self.client.patch(
            f"/website/digi-class/sections/{section['id']}",
            {"title": "Athletics", "subtitle": "Track and field."},
            content_type="application/json",
        )
        self.assertEqual(renamed.status_code, 200, renamed.content)
        self.assertEqual(renamed.json()["data"]["title"], "Athletics")

        payload = self.client.get("/public/site").json()["data"]["digiClass"]
        rows = {row["key"]: row for row in payload["sections"]}
        self.assertEqual(rows[section["key"]]["title"], "Athletics")
        self.assertIn(section["key"], [row["group"] for row in payload["items"]])

    def test_delete_rejected_while_section_has_items(self):
        section = self.create_section().json()["data"]
        self.client.post(
            "/website/digi-class/items",
            {"title": "Long jump pit", "group": section["key"]},
            content_type="application/json",
        )
        response = self.client.delete(f"/website/digi-class/sections/{section['id']}")
        self.assertEqual(response.status_code, 400, response.content)

        self.client.delete(
            f"/website/digi-class/items/{self._item_id(section['key'])}"
        )
        response = self.client.delete(f"/website/digi-class/sections/{section['id']}")
        self.assertEqual(response.status_code, 200, response.content)

    def _item_id(self, group):
        from website.models import DigiClassItem

        return DigiClassItem.objects.get(group=group).pk


class NoticeTests(WebsiteTestBase):
    def setUp(self):
        self.enable_website(published=True)
        from accounts.models import User

        super_admin = User.objects.create_user(
            username="sa-notices", password="pass12345x", role="superadmin"
        )
        super_admin.is_staff = True
        super_admin.is_superuser = True
        super_admin.save()
        self.token = self.login_token(super_admin)
        self.client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {self.token}"

    def test_public_payload_lists_active_notices_in_order(self):
        from website.models import SiteNotice

        SiteNotice.objects.create(text="Admission open", url="/admission", sort_order=0)
        SiteNotice.objects.create(text="Hidden notice", is_active=False, sort_order=1)
        SiteNotice.objects.create(text="Discount on fees", sort_order=2)

        response = self.client.get("/public/site")
        notices = response.json()["data"]["notices"]
        self.assertEqual([n["text"] for n in notices], ["Admission open", "Discount on fees"])
        self.assertEqual(notices[0]["url"], "/admission")

    def test_crud_and_public_reflects_changes(self):
        created = self.client.post(
            "/website/notices",
            {"text": "Holiday tomorrow", "url": "/about"},
            content_type="application/json",
        )
        self.assertEqual(created.status_code, 201, created.content)
        notice_id = created.json()["data"]["id"]

        listed = self.client.get("/website/notices")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.json()["data"][0]["text"], "Holiday tomorrow")

        updated = self.client.patch(
            f"/website/notices/{notice_id}",
            {"text": "Holiday moved", "isActive": False},
            content_type="application/json",
        )
        self.assertEqual(updated.status_code, 200, updated.content)
        self.assertFalse(updated.json()["data"]["isActive"])

        public = self.client.get("/public/site")
        self.assertEqual(public.json()["data"]["notices"], [])

        deleted = self.client.delete(f"/website/notices/{notice_id}")
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(self.client.get("/website/notices").json()["data"], [])

    def test_blank_text_rejected(self):
        response = self.client.post(
            "/website/notices", {"text": "   "}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 400)

    def test_admin_writes_content_but_others_forbidden(self):
        """Two-role CMS (WEBSITE_SPLIT_PLAN.md): the institute admin is part of
        the content team (notices etc.), teachers/parents still get 403."""
        from accounts.models import User

        admin = User.objects.create_user(
            username="notice-admin", password="pass12345x", role="admin"
        )
        client = Client()
        response = client.post(
            "/website/notices",
            {"text": "X"},
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.login_token(admin)}",
        )
        self.assertEqual(response.status_code, 201, response.content)

        for role in ("teacher", "parent"):
            other = User.objects.create_user(
                username=f"notice-{role}", password="pass12345x", role=role
            )
            denied = client.post(
                "/website/notices",
                {"text": "X"},
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {self.login_token(other)}",
            )
            self.assertEqual(denied.status_code, 403, role)


class CommitteeTests(WebsiteTestBase):
    def setUp(self):
        self.enable_website(published=True)
        from accounts.models import User

        super_admin = User.objects.create_user(
            username="sa-committee", password="pass12345x", role="superadmin"
        )
        super_admin.is_staff = True
        super_admin.is_superuser = True
        super_admin.save()
        self.token = self.login_token(super_admin)
        self.client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {self.token}"

    def test_public_payload_lists_active_members_in_order(self):
        from website.models import CommitteeMember

        CommitteeMember.objects.create(
            position="Chairperson", name="Shoma Zahid", sort_order=0
        )
        CommitteeMember.objects.create(
            position="Members Secretary", name="Hidden Person",
            is_active=False, sort_order=1,
        )
        CommitteeMember.objects.create(
            position="Treasurer", name="Noor Jahan Shams", sort_order=2
        )

        response = self.client.get("/public/site")
        committee = response.json()["data"]["committee"]
        self.assertEqual(
            [(m["position"], m["name"]) for m in committee],
            [("Chairperson", "Shoma Zahid"), ("Treasurer", "Noor Jahan Shams")],
        )

    def test_crud_keeps_optional_contact_fields(self):
        created = self.client.post(
            "/website/committee",
            {
                "position": "Teacher's Representative",
                "name": "Md. Harun Or-rashid",
                "designation": "Senior Teacher",
                "phone": "01896-281601",
                "email": "harun@mahaad.edu.bd",
                "note": "Available after 2 pm",
            },
            content_type="application/json",
        )
        self.assertEqual(created.status_code, 201, created.content)
        member = created.json()["data"]
        self.assertEqual(member["designation"], "Senior Teacher")
        self.assertEqual(member["phone"], "01896-281601")
        self.assertEqual(member["email"], "harun@mahaad.edu.bd")
        self.assertEqual(member["note"], "Available after 2 pm")

        updated = self.client.patch(
            f"/website/committee/{member['id']}",
            {"phone": "01753-555222", "isActive": False},
            content_type="application/json",
        )
        self.assertEqual(updated.status_code, 200, updated.content)
        self.assertEqual(updated.json()["data"]["phone"], "01753-555222")

        public = self.client.get("/public/site")
        self.assertEqual(public.json()["data"]["committee"], [])

        deleted = self.client.delete(f"/website/committee/{member['id']}")
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(self.client.get("/website/committee").json()["data"], [])

    def test_position_and_name_required(self):
        response = self.client.post(
            "/website/committee",
            {"position": "Chairperson", "name": "   "},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)


class TrusteeTests(WebsiteTestBase):
    """Board of Trustees: own model, own CRUD, public list + profile endpoint."""

    def setUp(self):
        self.enable_website(published=True)
        from accounts.models import User

        super_admin = User.objects.create_user(
            username="sa-trustee", password="pass12345x", role="superadmin"
        )
        super_admin.is_staff = True
        super_admin.is_superuser = True
        super_admin.save()
        self.client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {self.login_token(super_admin)}"

    def test_slug_is_derived_and_unique(self):
        from website.models import Trustee

        first = Trustee.objects.create(position="Chairman", name="Md. Harun Or-rashid")
        self.assertEqual(first.slug, "md-harun-or-rashid")
        second = Trustee.objects.create(position="Trustee", name="Md. Harun Or-rashid")
        self.assertEqual(second.slug, "md-harun-or-rashid-2")
        # Non-Latin names still get a reachable URL.
        bangla = Trustee.objects.create(position="Trustee", name="শাহিদুল ইসলাম")
        self.assertTrue(bangla.slug.startswith("trustee"))

    def test_public_payload_lists_active_without_biography(self):
        from website.models import Trustee

        Trustee.objects.create(
            position="Chairman", name="Shoma Zahid", career="Long biography", sort_order=0
        )
        Trustee.objects.create(
            position="Trustee", name="Hidden Person", is_active=False, sort_order=1
        )
        rows = self.client.get("/public/site").json()["data"]["trustees"]
        self.assertEqual([row["name"] for row in rows], ["Shoma Zahid"])
        self.assertNotIn("career", rows[0])
        self.assertNotIn("message", rows[0])

    def test_public_profile_serves_career_and_message(self):
        from website.models import Trustee

        trustee = Trustee.objects.create(
            position="Chairman",
            name="Shoma Zahid",
            career="Par-1\n\nPar-2",
            message="Welcome to our school.",
        )
        response = self.client.get(f"/public/trustees/{trustee.slug}")
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()["data"]
        self.assertEqual(data["career"], "Par-1\n\nPar-2")
        self.assertEqual(data["message"], "Welcome to our school.")

    def test_public_profile_404_cases(self):
        from website.models import Trustee

        inactive = Trustee.objects.create(position="Trustee", name="Quiet Person", is_active=False)
        self.assertEqual(
            self.client.get(f"/public/trustees/{inactive.slug}").status_code, 404
        )
        self.assertEqual(self.client.get("/public/trustees/nope").status_code, 404)

    def test_profile_and_list_hidden_when_unpublished(self):
        from website.models import Trustee, WebsiteConfig

        trustee = Trustee.objects.create(position="Trustee", name="Someone")
        config = WebsiteConfig.objects.get(pk=1)
        config.is_published = False
        config.save()
        self.assertEqual(self.client.get("/public/site").status_code, 404)
        self.assertEqual(
            self.client.get(f"/public/trustees/{trustee.slug}").status_code, 404
        )

    def test_crud_keeps_biography_and_slug(self):
        created = self.client.post(
            "/website/trustees",
            {
                "position": "Chairman",
                "name": "Md. Harun Or-rashid",
                "designation": "Founder",
                "career": "B.Sc in Civil Engineering.\nRetired government officer.",
                "message": "Be kind, work hard.",
                "treeLevel": 2,
            },
            content_type="application/json",
        )
        self.assertEqual(created.status_code, 201, created.content)
        trustee = created.json()["data"]
        self.assertEqual(trustee["slug"], "md-harun-or-rashid")
        self.assertEqual(trustee["treeLevel"], 2)
        self.assertEqual(trustee["career"], "B.Sc in Civil Engineering.\nRetired government officer.")

        updated = self.client.patch(
            f"/website/trustees/{trustee['id']}",
            {"slug": "harun-sir", "message": ""},
            content_type="application/json",
        )
        self.assertEqual(updated.status_code, 200, updated.content)
        self.assertEqual(updated.json()["data"]["slug"], "harun-sir")
        self.assertEqual(updated.json()["data"]["message"], "")

        # A partial edit keeps the required fields intact.
        renamed = self.client.patch(
            f"/website/trustees/{trustee['id']}",
            {"designation": "Chairperson Emeritus"},
            content_type="application/json",
        )
        self.assertEqual(renamed.status_code, 200, renamed.content)

        deleted = self.client.delete(f"/website/trustees/{trustee['id']}")
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(self.client.get("/website/trustees").json()["data"], [])

    def test_validation_errors(self):
        missing = self.client.post(
            "/website/trustees",
            {"position": "Chairman", "name": "   "},
            content_type="application/json",
        )
        self.assertEqual(missing.status_code, 400)

        from website.models import Trustee

        Trustee.objects.create(position="Trustee", name="Taken Slug")
        clash = self.client.post(
            "/website/trustees",
            {"position": "Trustee", "name": "New", "slug": "taken-slug"},
            content_type="application/json",
        )
        self.assertEqual(clash.status_code, 400)

        reserved = self.client.post(
            "/website/trustees",
            {"position": "Trustee", "name": "New", "slug": "board-of-trustees"},
            content_type="application/json",
        )
        self.assertEqual(reserved.status_code, 400)

    def test_page_copy_roundtrip(self):
        saved = self.client.post(
            "/website/page-copy",
            {"trusteesHeading": "Our Trustees", "trusteesLead": "Meet the board."},
            content_type="application/json",
        )
        self.assertEqual(saved.status_code, 200, saved.content)
        copy = self.client.get("/public/site").json()["data"]["pageCopy"]
        self.assertEqual(copy["trusteesHeading"], "Our Trustees")
        self.assertEqual(copy["trusteesLead"], "Meet the board.")

    def test_nav_and_sitemap_include_trustees(self):
        nav = self.client.get("/public/site").json()["data"]["nav"]
        trustee_item = next(item for item in nav if item["key"] == "trustees")
        self.assertEqual(trustee_item["path"], "/board-of-trustees")
        sitemap = self.client.get("/sitemap.xml").content.decode("utf-8")
        self.assertIn("/board-of-trustees", sitemap)

    def test_trustees_key_can_be_hidden_and_nested(self):
        from website.models import WebsiteConfig

        hidden = self.client.put(
            "/website/config",
            {"hiddenNavKeys": ["trustees"]},
            content_type="application/json",
        )
        self.assertEqual(hidden.status_code, 200, hidden.content)
        nav = self.client.get("/public/site").json()["data"]["nav"]
        self.assertNotIn("trustees", [item["key"] for item in nav])

        nested = self.client.put(
            "/website/config",
            {"hiddenNavKeys": [], "navNesting": {"trustees": "about"}},
            content_type="application/json",
        )
        self.assertEqual(nested.status_code, 200, nested.content)
        nav = self.client.get("/public/site").json()["data"]["nav"]
        about = next(item for item in nav if item["key"] == "about")
        self.assertEqual([child["key"] for child in about["children"]], ["trustees"])
        self.assertTrue(WebsiteConfig.objects.get(pk=1).nav_nesting)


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
        for path in ("/", "/about", "/messages", "/admission-info", "/digital-class",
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


class MapResolverTests(SimpleTestCase):
    """Google Maps share links become embeddable URLs (no network needed)."""

    def test_place_link_uses_pin_coordinates(self):
        from website.maps import resolve_map_embed

        src = resolve_map_embed(
            "https://www.google.com/maps/place/MA+HAAD/@23.8697714,90.3852616,17z"
            "/data=!4m6!3m5!8m2!3d23.8697714!4d90.3870305"
        )
        self.assertEqual(
            src,
            "https://maps.google.com/maps?q=23.8697714,90.3870305&z=17&output=embed",
        )

    def test_embed_url_passes_through(self):
        from website.maps import resolve_map_embed

        url = "https://www.google.com/maps/embed?pb=abc123"
        self.assertEqual(resolve_map_embed(url), url)

    def test_text_query_link_embeds_without_network(self):
        from website.maps import resolve_map_embed

        src = resolve_map_embed("https://maps.google.com/?q=Gulshan+Avenue+Dhaka")
        self.assertEqual(
            src,
            "https://maps.google.com/maps?q=Gulshan+Avenue+Dhaka&output=embed",
        )

    def test_non_maps_links_rejected(self):
        from website.maps import resolve_map_embed

        self.assertEqual(resolve_map_embed("https://example.com/map"), "")
        self.assertEqual(resolve_map_embed("javascript:alert(1)"), "")
        self.assertEqual(resolve_map_embed(""), "")

    def test_short_link_follows_redirect(self):
        from unittest import mock

        from website import maps

        final = (
            "https://www.google.com/maps/place/X/@23.86,90.38,17z"
            "/data=!8m2!3d23.8697714!4d90.3870305"
        )
        with mock.patch.object(maps, "_follow", return_value=final):
            src = maps.resolve_map_embed("https://maps.app.goo.gl/NJwkidbEyKVhPR3N7")
        self.assertEqual(
            src,
            "https://maps.google.com/maps?q=23.8697714,90.3870305&z=17&output=embed",
        )

    def test_short_link_unreachable_returns_empty(self):
        from unittest import mock
        import urllib.error

        from website import maps

        with mock.patch.object(
            maps, "_follow", side_effect=urllib.error.URLError("no network")
        ):
            self.assertEqual(maps.resolve_map_embed("https://maps.app.goo.gl/abc"), "")
