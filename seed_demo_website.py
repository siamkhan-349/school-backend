# seed_demo_website.py — writes SVG placeholder art into MEDIA_ROOT and
# fills every website content table with realistic demo data, then bumps
# content_version so the ETag rotates. Run: python seed_demo_website.py
import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from website.models import (  # noqa: E402
    AboutContent, AdmissionContent, Campus, ContactInfo, CustomPage,
    DigiClassContent, DigiClassItem, GalleryAlbum, GalleryImage, HeroSlide,
    HomeContent, SiteMessage, SiteStat, WebsiteConfig,
)


# ---------------------------------------------------------------- SVG factory
def svg(c1, c2, motif, accent="#c8a24a"):
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1600 900" '
        'preserveAspectRatio="xMidYMid slice">'
        f'<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
        f'<stop offset="0" stop-color="{c1}"/><stop offset="1" stop-color="{c2}"/>'
        '</linearGradient></defs>'
        '<rect width="1600" height="900" fill="url(#g)"/>'
        '<circle cx="1300" cy="160" r="260" fill="#ffffff" opacity="0.06"/>'
        '<circle cx="280" cy="820" r="340" fill="#ffffff" opacity="0.05"/>'
        f'<circle cx="1500" cy="720" r="180" fill="{accent}" opacity="0.18"/>'
        '<g fill="none" stroke="#ffffff" stroke-opacity="0.6" stroke-width="9" '
        'stroke-linecap="round" stroke-linejoin="round" '
        f'transform="translate(668,338) scale(2.6)">{motif}</g>'
        '</svg>'
    )


M_BOOK = '<path d="M30 8c-4-3-10-4-18-4v50c8 0 14 1 18 4 4-3 10-4 18-4V4c-8 0-14 1-18 4v50"/>'
M_CAP = ('<path d="M4 26 40 8l36 18-36 18z"/><path d="M16 34v14c0 6 10 11 24 11s24-5 24-11V34"/>'
         '<path d="M76 26v24"/>')
M_FLASK = ('<path d="M30 6v16L10 66a7 7 0 0 0 6 10h48a7 7 0 0 0 6-10L50 22V6"/>'
           '<path d="M24 6h32"/><path d="M18 48h44"/>')
M_LAPTOP = ('<path d="M8 14h64v42H8z"/><path d="M2 68h76l-6-10H8z"/><path d="M30 42l10-12 8 8 8-10"/>')
M_PEN = ('<path d="M12 68l8-2 44-44-6-8-44 44z"/><path d="M56 10l14 14"/>')
M_TROPHY = ('<path d="M26 8h28v16a14 14 0 0 1-28 0z"/><path d="M26 12H14a12 12 0 0 0 12 16"/>'
            '<path d="M54 12h12a12 12 0 0 1-12 16"/><path d="M40 40v14"/><path d="M28 68h24l4-12H24z"/>')


def gallery_svg(c1, c2, motif, accent=None):
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 900 600" '
        'preserveAspectRatio="xMidYMid slice">'
        f'<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
        f'<stop offset="0" stop-color="{c1}"/><stop offset="1" stop-color="{c2}"/>'
        '</linearGradient></defs>'
        f'<rect width="900" height="600" fill="url(#g)"/>'
        '<circle cx="760" cy="80" r="150" fill="#ffffff" opacity="0.08"/>'
        '<circle cx="120" cy="540" r="200" fill="#ffffff" opacity="0.06"/>'
        '<g fill="none" stroke="#ffffff" stroke-opacity="0.55" stroke-width="10" '
        'stroke-linecap="round" stroke-linejoin="round" '
        f'transform="translate(360,230) scale(2.2)">{motif}</g>'
        '</svg>'
    )


def portrait_svg(bg, name):
    # Flat portrait placeholder: circle head + shoulders on a tinted card.
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 400" '
        'preserveAspectRatio="xMidYMid slice">'
        f'<rect width="400" height="400" fill="{bg}"/>'
        '<circle cx="320" cy="90" r="110" fill="#ffffff" opacity="0.07"/>'
        '<circle cx="200" cy="158" r="74" fill="#ffffff" opacity="0.9"/>'
        '<path d="M60 400c0-90 62-150 140-150s140 60 140 150z" fill="#ffffff" opacity="0.9"/>'
        f'<text x="200" y="386" font-family="Georgia,serif" font-size="26" fill="#1e3a8a" '
        f'text-anchor="middle" opacity="0.85">{name}</text>'
        '</svg>'
    )


IMAGES = {
    "photos/website/hero_1.svg": svg("#1e3a8a", "#3b5bb5", M_CAP),
    "photos/website/hero_2.svg": svg("#16307a", "#2e4fa8", M_BOOK),
    "photos/website/hero_3.svg": svg("#1c3480", "#3f63c4", M_FLASK),
    "photos/website/about.svg": svg("#24408f", "#4a6cc8", M_TROPHY),
    "photos/website/campus_main.svg": svg("#1e3a8a", "#3b5bb5", M_CAP, "#d9b45c"),
    "photos/website/campus_city.svg": svg("#28437f", "#516fc0", M_BOOK, "#d9b45c"),
    "photos/website/digi_hero.svg": svg("#152a6b", "#3452a5", M_LAPTOP),
    "photos/messages/chairperson.svg": portrait_svg("#24436e", "Chairperson"),
    "photos/messages/principal.svg": portrait_svg("#3d4d2e", "Principal"),
    "photos/gallery/campus_1.svg": gallery_svg("#1e3a8a", "#3b5bb5", M_CAP),
    "photos/gallery/campus_2.svg": gallery_svg("#233e8c", "#4566bb", M_BOOK),
    "photos/gallery/campus_3.svg": gallery_svg("#1f3676", "#3d5fae", M_TROPHY),
    "photos/gallery/science_1.svg": gallery_svg("#185a8c", "#2f7fb5", M_FLASK, "#7ec8e3"),
    "photos/gallery/science_2.svg": gallery_svg("#1b4f83", "#3a7fae", M_LAPTOP, "#7ec8e3"),
    "photos/gallery/science_3.svg": gallery_svg("#205d8f", "#3b8dbd", M_PEN, "#7ec8e3"),
}

MEDIA_ROOT = Path(settings.MEDIA_ROOT)
for rel, content in IMAGES.items():
    target = MEDIA_ROOT / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
print(f"images written: {len(IMAGES)}")

# ---------------------------------------------------------------- site config
cfg = WebsiteConfig.objects.get(pk=1)
cfg.site_title = ""  # blank -> falls back to the school name
cfg.tagline = "Learning today, leading tomorrow."
cfg.footer_text = (
    "Sunrise Model School is a community of learners dedicated to academic "
    "excellence, character and service since 1989."
)
cfg.facebook_url = "https://facebook.com/sunrisemodelschool"
cfg.youtube_url = "https://youtube.com/@sunrisemodelschool"
cfg.instagram_url = "https://instagram.com/sunrisemodelschool"
cfg.whatsapp_number = "+8801712345678"
cfg.meta_title = "Sunrise Model School"
cfg.meta_description = (
    "A leading private school offering science, commerce and arts programs "
    "from playgroup to higher secondary, with two modern campuses."
)
cfg.is_published = True
cfg.save()

# ---------------------------------------------------------------- home
home, _ = HomeContent.objects.get_or_create(pk=1)
home.about_eyebrow = "About Our School"
home.about_heading = "A tradition of excellence since 1989"
home.about_body = (
    "From a single classroom block to two thriving campuses, Sunrise Model "
    "School has grown with one goal: helping every student discover their "
    "strengths and reach higher."
)
home.about_cta_label = "Read more about us"
home.about_image = "photos/website/about.svg"
home.message_teaser_heading = "Words from our leaders"
home.gallery_heading = "Campus Moments"
home.gallery_limit = 6
home.cta_heading = "Admissions open for the 2027 session"
home.cta_body = (
    "Limited seats from playgroup to class XI. Visit the campus or apply "
    "online before the deadline."
)
home.cta_label = "Apply for Admission"
home.cta_url = "/admission"
home.campus_heading = "Two campuses, one standard of care"
home.campus_body = (
    "Both campuses share the same curriculum, library network and pastoral "
    "care standards, so every student gets the full Sunrise experience."
)
home.save()

HeroSlide.objects.all().delete()
HeroSlide.objects.bulk_create([
    HeroSlide(image="photos/website/hero_1.svg", title="Welcome to Sunrise Model School",
              subtitle="Nurturing curious minds for 35 years — from playgroup to higher secondary.",
              cta_label="Explore Admissions", cta_url="/admission", sort_order=0),
    HeroSlide(image="photos/website/hero_2.svg", title="Knowledge that travels far",
              subtitle="A library, labs and clubs that turn classroom lessons into lifelong skills.",
              cta_label="Our Programs", cta_url="/digi-class", sort_order=1),
    HeroSlide(image="photos/website/hero_3.svg", title="Where curiosity meets opportunity",
              subtitle="Science fairs, Olympiad teams and a robotics studio under one roof.",
              cta_label="Visit Campus", cta_url="/contact", sort_order=2),
])

SiteStat.objects.all().delete()
SiteStat.objects.bulk_create([
    SiteStat(label="Students Enrolled", value="2,400+", sort_order=0),
    SiteStat(label="Dedicated Teachers", value="120+", sort_order=1),
    SiteStat(label="Years of Excellence", value="35", sort_order=2),
    SiteStat(label="Passing Rate", value="98%", sort_order=3),
])

# ---------------------------------------------------------------- campuses
Campus.objects.all().delete()
Campus.objects.bulk_create([
    Campus(name="Main Campus", address="24/A Gulshan Avenue, Dhaka 1212, Bangladesh",
           phone="+880 2 9876543", email="main@sunriseschool.edu.bd",
           image="photos/website/campus_main.svg", is_main=True, sort_order=0,
           facilities=["Science Laboratories", "Central Library", "Auditorium", "Football Field"]),
    Campus(name="City Campus", address="7 Dhanmondi Road 9, Dhaka 1209, Bangladesh",
           phone="+880 2 9123456", email="city@sunriseschool.edu.bd",
           image="photos/website/campus_city.svg", sort_order=1,
           facilities=["Computer Labs", "Art Studio", "Cafeteria", "Indoor Games Room"]),
])

# ---------------------------------------------------------------- about
about, _ = AboutContent.objects.get_or_create(pk=1)
about.eyebrow = "About Us"
about.heading = "Shaping character alongside curriculum"
about.intro = (
    "We believe a school should build more than report cards. Our students "
    "graduate as confident communicators, careful thinkers and kind neighbours."
)
about.history = (
    "Sunrise Model School opened in 1989 with 42 students and six teachers "
    "in a rented house.\nBy 2001 the Main Campus was built, and in 2012 the "
    "City Campus followed.\nToday more than 2,400 students study here, guided "
    "by 120 dedicated teachers.\nOur alumni now study at leading universities "
    "at home and abroad — and many send their own children back to us."
)
about.mission = (
    "To provide an inclusive, values-driven education that develops academic "
    "mastery, creative confidence and a lifelong love of learning."
)
about.vision = (
    "A generation of graduates who lead with integrity — in Bangladesh and "
    "beyond."
)
about.values = [{"title": "Integrity First", "body": "Honest work, honest words — in exams and in life."},
                {"title": "Curiosity Always", "body": "Questions are welcome; so are messy experiments."},
                {"title": "Every Child", "body": "Small classes mean no student is invisible."},
                {"title": "Service", "body": "Each year group adopts one community project."}]
about.established_year = "1989"
about.save()

# ---------------------------------------------------------------- messages
SiteMessage.objects.all().delete()
SiteMessage.objects.bulk_create([
    SiteMessage(role="chairperson", name="Mrs. Rahima Akter",
                designation="Chairperson, Governing Board",
                photo="photos/messages/chairperson.svg",
                body="Thirty-five years ago we started with one promise: treat every child as our own.\n"
                     "That promise has not changed. It guides how we hire teachers, design classrooms "
                     "and discipline — always with dignity first.\n"
                     "When you walk into a Sunrise classroom you will see order without fear and "
                     "laughter without chaos. That balance is deliberate, and it is our proudest "
                     "achievement.",
                sort_order=0),
    SiteMessage(role="principal", name="Dr. Kamal Hossain",
                designation="Principal",
                photo="photos/messages/principal.svg",
                body="Dear parents and students,\n"
                     "Exams measure memory; education builds a person. At Sunrise we invest in both — "
                     "strong academic scaffolds and equally strong human values.\n"
                     "Our teachers are mentors first. Our results — a 98% pass rate and national "
                     "Olympiad wins — follow naturally from that culture.\n"
                     "I invite you to visit a class, talk to our students, and see the Sunrise "
                     "difference for yourself.",
                sort_order=1),
])

# ---------------------------------------------------------------- admission
adm, _ = AdmissionContent.objects.get_or_create(pk=1)
adm.heading = "Join the Sunrise family"
adm.intro = (
    "Admissions for the 2027 session are now open. We accept applications "
    "from playgroup through class XI, subject to seat availability."
)
adm.requirements = ["Birth certificate (attested copy)", "Four passport-size photographs",
                    "Previous year's mark sheet (for class I and above)",
                    "Transfer certificate from the previous school",
                    "Parent's/guardian's NID copy"]
adm.steps = [{"title": "Collect the form", "body": "From the school office (9 AM–3 PM, Sun–Thu) or download the brochure."},
             {"title": "Submit documents", "body": "Attach the requirements above and the taster fee receipt."},
             {"title": "Assessment", "body": "A friendly assessment: play-based for pre-schoolers, written for class I and above."},
             {"title": "Confirmation", "body": "Results within seven working days, followed by a welcome meeting."}]
adm.fee_note = ("Application form: BDT 500 (non-refundable).\n Monthly tuition from BDT 3,500 "
                "depending on class; sibling discounts available.")
adm.deadline = "2027-03-31"
adm.brochure = ""  # no PDF file in demo
adm.image = "photos/website/campus_main.svg"
adm.save()

# ---------------------------------------------------------------- digi class
digi, _ = DigiClassContent.objects.get_or_create(pk=1)
digi.heading = "Digital Class"
digi.intro = ("Our classrooms pair chalkboards with smartboards, and librarians "
              "with cloud content — so lessons land in more than one sense.")
digi.body = ("Every science room has a digital probe kit; every class VI+ student has a "
             "managed school tablet for lesson videos.\nRecorded lessons are shared after "
             "class, so revision never depends on memory alone.")
digi.image = "photos/website/digi_hero.svg"
digi.video_url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
digi.save()

DigiClassItem.objects.all().delete()
DigiClassItem.objects.bulk_create([
    DigiClassItem(title="Interactive Smart Boards", category="Smart Board", is_active=True,
                  description="Every-year classrooms for I–V, all subject rooms in VI–XII.", sort_order=0),
    DigiClassItem(title="Computer Lab (60 machines)", category="Computer Lab", is_active=True,
                  description="Two labs with gigabit internet and ICT curriculum support.", sort_order=1),
    DigiClassItem(title="Robotics & Coding Club", category="Extracurricular", is_active=True,
                  description="Arduino starter kits for class VII+; national-level mentors.", sort_order=2),
    DigiClassItem(title="Digital Library", category="Library", is_active=True,
                  description="24,000+ e-books and past papers via the school portal.", sort_order=3),
])

# ---------------------------------------------------------------- gallery
GalleryAlbum.objects.all().delete()
a1 = GalleryAlbum.objects.create(title="Campus Life", slug="campus-life",
                                 description="Everyday moments around our two campuses.",
                                 cover="photos/gallery/campus_1.svg")
a2 = GalleryAlbum.objects.create(title="Science Fair 2026", slug="science-fair-2026",
                                 description="Experiments, judges and very proud teams.",
                                 cover="photos/gallery/science_1.svg")
GalleryImage.objects.bulk_create([
    GalleryImage(album=a1, image="photos/gallery/campus_1.svg", caption="Morning assembly", sort_order=0),
    GalleryImage(album=a1, image="photos/gallery/campus_2.svg", caption="Reading hour", sort_order=1),
    GalleryImage(album=a1, image="photos/gallery/campus_3.svg", caption="Annual sports day", sort_order=2),
    GalleryImage(album=a2, image="photos/gallery/science_1.svg", caption="Chemistry corner", sort_order=0),
    GalleryImage(album=a2, image="photos/gallery/science_2.svg", caption="Robotics demo", sort_order=1),
    GalleryImage(album=a2, image="photos/gallery/science_3.svg", caption="Best project award", sort_order=2),
])

# ---------------------------------------------------------------- contact
ci, _ = ContactInfo.objects.get_or_create(pk=1)
ci.address = "24/A Gulshan Avenue, Dhaka 1212, Bangladesh"
ci.phones = ["+880 2 9876543", "+880 1712 345678"]
ci.email = "info@sunriseschool.edu.bd"
ci.office_hours = "Sunday–Thursday, 9:00 AM – 3:00 PM (closed on government holidays)"
ci.map_url = "https://maps.google.com/?q=Gulshan+Avenue+Dhaka"
ci.map_embed = ""
ci.save()

# ---------------------------------------------------------------- custom page
CustomPage.objects.get_or_create(
    slug="facilities",
    defaults=dict(title="School Facilities", show_in_nav=True, is_published=True,
                  body="Science Laboratories\nTwo physics, two chemistry and two biology labs fully equipped.\n\n"
                       "Library & Digital Library\n24,000 printed titles plus an e-library with past papers.\n\n"
                       "Sports Complex\nFootball field, cricket practice pitch and indoor games room.\n\n"
                       "Auditorium\n500-seat hall used for assemblies, drama and seminars.",
                  meta_title="School Facilities — Sunrise Model School"),
)

# final content_version bump so the ETag rotates immediately
cfg.content_version = int(cfg.content_version or 0) + 1
cfg.save(update_fields=["content_version"])

counts = {
    "slides": HeroSlide.objects.count(), "stats": SiteStat.objects.count(),
    "campuses": Campus.objects.count(), "messages": SiteMessage.objects.count(),
    "albums": GalleryAlbum.objects.count(), "gallery_images": GalleryImage.objects.count(),
    "digi_items": DigiClassItem.objects.count(), "pages": CustomPage.objects.count(),
}
print("seed complete:", counts)
