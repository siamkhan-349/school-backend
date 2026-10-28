"""Seed demo content for the public website module.

Run: python manage.py seed_website

Idempotent — get_or_create only, never overwrites edited content. Seeds
placeholder text (no binary assets); the UI shows empty states for images.
"""

from django.core.management.base import BaseCommand

from website.models import (
    AboutContent,
    AdmissionContent,
    Campus,
    ContactInfo,
    CustomPage,
    DigiClassContent,
    GalleryAlbum,
    HeroSlide,
    HomeContent,
    SiteFaq,
    SiteFeature,
    SiteMessage,
    SiteStat,
    SiteTestimonial,
    WebsiteConfig,
)


class Command(BaseCommand):
    help = "Seed demo website content (config, sections, slides, stats, campuses, messages, album)."

    def handle(self, *args, **options):
        WebsiteConfig.objects.get_or_create(
            pk=1, defaults={"is_published": False, "theme_key": "classic"}
        )
        HomeContent.objects.get_or_create(pk=1, defaults={})
        AboutContent.objects.get_or_create(
            pk=1,
            defaults={
                "eyebrow": "About Us",
                "heading": "A school where every child matters",
                "intro": "We provide quality education in a safe, caring environment.",
                "values": [{"title": "Respect", "body": ""}, {"title": "Excellence", "body": ""}],
                "established_year": "2001",
            },
        )
        AdmissionContent.objects.get_or_create(
            pk=1,
            defaults={"heading": "Admission Open", "intro": "Applications welcome for the new academic year."},
        )
        DigiClassContent.objects.get_or_create(
            pk=1,
            defaults={"heading": "Digital Class", "intro": "Digital classrooms for modern learning."},
        )
        ContactInfo.objects.get_or_create(pk=1, defaults={})

        if HeroSlide.objects.count() == 0:
            HeroSlide.objects.create(
                title="Welcome to Our School",
                subtitle="Learning today, leading tomorrow.",
                cta_label="Learn More",
                cta_url="/about",
                sort_order=0,
            )
            HeroSlide.objects.create(
                title="Admission Open for the New Session",
                subtitle="Seats are limited. Contact the office.",
                cta_label="Admission",
                cta_url="/admission",
                sort_order=1,
            )
        if SiteStat.objects.count() == 0:
            for label, value, order in (
                ("Students", "1,200+", 0),
                ("Teachers", "48", 1),
                ("Years", "25", 2),
                ("Campuses", "2", 3),
            ):
                SiteStat.objects.get_or_create(
                    label=label, defaults={"value": value, "sort_order": order}
                )
        if Campus.objects.count() == 0:
            Campus.objects.get_or_create(
                name="Main Campus",
                defaults={
                    "address": "School Main Road",
                    "is_main": True,
                    "facilities": ["Library", "Science Lab", "Computer Lab"],
                    "sort_order": 0,
                },
            )
            Campus.objects.get_or_create(
                name="Junior Campus",
                defaults={"address": "Second Street", "sort_order": 1},
            )
        if SiteMessage.objects.count() == 0:
            SiteMessage.objects.create(
                role=SiteMessage.Role.CHAIRPERSON,
                name="Chairperson",
                designation="Chairperson, Governing Body",
                body=(
                    "Welcome. It is our privilege to guide an institution built on "
                    "discipline, curiosity and care. Our commitment is simple: every "
                    "child who walks through our gates finds a place to grow."
                ),
                sort_order=0,
            )
            SiteMessage.objects.create(
                role=SiteMessage.Role.PRINCIPAL,
                name="Principal",
                designation="Principal",
                body=(
                    "Dear guardians and students, our mission is to combine strong "
                    "academics with character. We measure success not only in results "
                    "but in the people our students become."
                ),
                sort_order=1,
            )
        if GalleryAlbum.objects.count() == 0:
            GalleryAlbum.objects.get_or_create(
                slug="campus-life", defaults={"title": "Campus Life"}
            )
        if SiteFeature.objects.count() == 0:
            for icon, title, body, order in (
                ("👩‍🏫", "Qualified teachers", "Experienced, trained subject specialists.", 0),
                ("💻", "Digital classrooms", "Smart boards and computer labs on campus.", 1),
                ("🛡️", "Safe campus", "Gated entry, CCTV and a full-time nurse.", 2),
                ("👥", "Small class size", "Every child is known by name.", 3),
            ):
                SiteFeature.objects.create(
                    icon=icon, title=title, body=body, sort_order=order
                )
        if SiteTestimonial.objects.count() == 0:
            SiteTestimonial.objects.create(
                quote="The teachers know my child as a person, not just a roll number.",
                name="A parent",
                role="Parent, Class 6",
                sort_order=0,
            )
            SiteTestimonial.objects.create(
                quote="Hands-on science classes made me want to study engineering.",
                name="An alumnus",
                role="Alumni, 2024 batch",
                sort_order=1,
            )
        if SiteFaq.objects.count() == 0:
            for question, answer, order in (
                (
                    "How do I apply for admission?",
                    "Fill in the online application and visit the office with the "
                    "birth certificate and last report card.",
                    0,
                ),
                (
                    "What are the fees?",
                    "Fees depend on the class. Ask the office for the current schedule.",
                    1,
                ),
                (
                    "Is school transport available?",
                    "Yes — routes and seat availability are confirmed at admission.",
                    2,
                ),
            ):
                SiteFaq.objects.create(question=question, answer=answer, sort_order=order)
        if CustomPage.objects.count() == 0:
            CustomPage.objects.get_or_create(
                slug="facilities",
                defaults={
                    "title": "Facilities",
                    "body": "Placeholder page. Edit this from the Website panel.",
                },
            )

        self.stdout.write(self.style.SUCCESS("Website demo content seeded."))
