"""Seed demo content for the public website module.

Run: python manage.py seed_website

Idempotent — get_or_create only, never overwrites edited content. Seeds
placeholder text (no binary assets); the UI shows empty states for images.
"""

from datetime import date, timedelta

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
    SiteNewsEvent,
    SiteStat,
    SiteTestimonial,
    WebsiteConfig,
)


class Command(BaseCommand):
    help = (
        "Seed demo website content (config, sections, slides, stats, campuses, "
        "messages, album, news & events)."
    )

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
                eyebrow="Welcome",
                title="Welcome to Our School",
                subtitle="Learning today, leading tomorrow.",
                cta_label="Learn More",
                cta_url="/about",
                sort_order=0,
            )
            HeroSlide.objects.create(
                eyebrow="Admission",
                title="Admission Open for the New Session",
                subtitle="Seats are limited. Contact the office.",
                cta_label="Admission",
                cta_url="/admission",
                secondary_cta_label="Contact Us",
                secondary_cta_url="/contact",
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

        # News & Events board: seed per type (4 entries each) so a page can be
        # seeded later without duplicating manually typed categories. Relative
        # dates keep the board alive: some upcoming, some recent past.
        today = date.today()
        news_event_seed = {
            SiteNewsEvent.Kind.NOTICE: [
                (
                    "Admission open for the new session",
                    "Applications for the 2027 academic session are now being accepted. "
                    "Collect the form from the office or apply online.\n"
                    "Last date of submission: within 15 days.",
                    -3,
                    "School Office",
                ),
                (
                    "Tuition fee payment reminder",
                    "Guardians are requested to clear the current month's tuition fee "
                    "by the 10th. Late payment may cause a seat review.",
                    -30,
                    "",
                ),
                (
                    "Winter uniform notice",
                    "From next month, the full winter uniform is mandatory for all "
                    "classes during assembly and class hours.",
                    -14,
                    "",
                ),
                (
                    "Holiday on account of annual sports day",
                    "Classes remain suspended tomorrow for the annual sports day "
                    "preparation. Regular classes resume the following day.",
                    5,
                    "",
                ),
            ],
            SiteNewsEvent.Kind.NEWS: [
                (
                    "Students shine in inter-school science fair",
                    "Our senior science team secured first place among 14 schools with "
                    "a low-cost water-purification model.",
                    -7,
                    "District Science Fair",
                ),
                (
                    "New computer lab inaugurated",
                    "A 30-seat computer lab with high-speed internet is now open for "
                    "students of classes 6 and above.",
                    -21,
                    "Main Campus",
                ),
                (
                    "Scholarship awarded to five students",
                    "Five students from classes 8–10 received merit scholarships "
                    "covering one full year of tuition.",
                    -45,
                    "",
                ),
                (
                    "Alumni donation funds new library books",
                    "The 2015 batch donated 400 new titles to the school library, "
                    "including reference books for board classes.",
                    -60,
                    "School Library",
                ),
            ],
            SiteNewsEvent.Kind.EVENT: [
                (
                    "Annual sports day",
                    "March-past, track events, kabaddi and prize distribution. "
                    "Guardians are cordially invited; gates open at 8:00 AM.",
                    14,
                    "Main Campus Playground",
                ),
                (
                    "Science & art exhibition",
                    "Class-wise projects on display. Parents may visit between "
                    "10:00 AM and 3:00 PM.",
                    25,
                    "School Auditorium",
                ),
                (
                    "Cultural program: annual day celebration",
                    "Songs, drama and dances performed by students of every house. "
                    "Entry by invitation card.",
                    40,
                    "School Auditorium",
                ),
                (
                    "Parent–teacher meeting day",
                    "Discuss the mid-term report card with class teachers. "
                    "Slots are allocated section-wise.",
                    7,
                    "Respective Classrooms",
                ),
            ],
            SiteNewsEvent.Kind.EXAM: [
                (
                    "First term examination begins",
                    "For classes 1–10 as per the published routine. Students must "
                    "reach the exam hall 15 minutes early with admit cards.",
                    20,
                    "Main Campus",
                ),
                (
                    "Pre-test examination for class 10",
                    "Board-preparation pre-test. Full syllabus; marks count toward "
                    "internal assessment.",
                    32,
                    "Exam Hall",
                ),
                (
                    "Class 5 scholarship screening test",
                    "Eligible students receive admit cards from their class teachers "
                    "three days before the test.",
                    10,
                    "Junior Campus",
                ),
                (
                    "Practical examination: science subjects",
                    "Physics, chemistry and biology practicals for classes 9–10, "
                    "held group-wise as posted on the notice board.",
                    28,
                    "Science Laboratories",
                ),
            ],
            SiteNewsEvent.Kind.MEETING: [
                (
                    "Monthly staff meeting",
                    "All teaching and non-teaching staff. Agenda: exam routine, "
                    "discipline updates and sports day duty roster.",
                    4,
                    "Conference Room",
                ),
                (
                    "Managing committee meeting",
                    "Quarterly review of infrastructure, fees and upcoming events. "
                    "Members are requested to attend on time.",
                    12,
                    "Committee Room",
                ),
                (
                    "Guardians' meeting for classes 8–10",
                    "Board-class guardians meet subject teachers to review "
                    "preparation before the pre-test.",
                    18,
                    "School Auditorium",
                ),
                (
                    "House captain coordination meeting",
                    "Student leaders plan sports-day responsibilities with the "
                    "games teacher.",
                    9,
                    "School Playground",
                ),
            ],
        }
        for kind, items in news_event_seed.items():
            if SiteNewsEvent.objects.filter(type=kind).count() == 0:
                for title, description, day_offset, location in items:
                    SiteNewsEvent.objects.create(
                        title=title,
                        description=description,
                        event_date=today + timedelta(days=day_offset),
                        type=kind,
                        location=location,
                        is_published=True,
                    )

        self.stdout.write(self.style.SUCCESS("Website demo content seeded."))
