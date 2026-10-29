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
from events.models import Event  # noqa: E402
from website.models import (  # noqa: E402
    AboutContent, AdmissionContent, Campus, ContactInfo, CustomPage,
    DigiClassContent, DigiClassItem, DigiClassSection, GalleryAlbum, GalleryImage,
    HeroSlide, HomeContent, SiteFaq, SiteFeature, SiteMessage, SiteNotice,
    SiteStat, SiteTestimonial, WebsiteConfig,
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
M_BOARD = ('<rect x="6" y="8" width="68" height="42" rx="5"/><path d="M40 50v9"/><path d="M26 64h28"/>'
           '<path d="M18 21h44"/><path d="M18 31h30"/><path d="M18 41h20"/>')
M_ROBOT = ('<rect x="20" y="20" width="40" height="32" rx="9"/><circle cx="33" cy="33" r="3.5"/>'
           '<circle cx="47" cy="33" r="3.5"/><path d="M33 43h14"/><path d="M40 20v-9"/>'
           '<circle cx="40" cy="8" r="3"/><path d="M20 31H13"/><path d="M60 31h7"/>'
           '<path d="M28 52v10"/><path d="M52 52v10"/>')
M_PEN = ('<path d="M12 68l8-2 44-44-6-8-44 44z"/><path d="M56 10l14 14"/>')
M_TABLET = ('<rect x="20" y="4" width="40" height="64" rx="6"/><path d="M34 60h12"/>'
            '<path d="M30 18h20"/><path d="M30 28h20"/><path d="M30 38h12"/>')
M_POINTER = ('<path d="M22 42V24a5 5 0 0 1 10 0v12"/><path d="M32 34V14a5 5 0 0 1 10 0v20"/>'
             '<path d="M42 34V20a5 5 0 0 1 10 0v20"/><path d="M52 40v-6a5 5 0 0 1 10 0v16"/>'
             '<path d="M62 50a22 22 0 0 1-22 22H32a20 20 0 0 1-14-6l-8-9a5 5 0 0 1 7-7l5 5"/>')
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
    "photos/website/digital_class_smart_board.svg": svg("#1e3a8a", "#3b5bb5", M_BOARD),
    "photos/website/digital_class_computer_lab.svg": svg("#185a8c", "#2f7fb5", M_LAPTOP, "#7ec8e3"),
    "photos/website/digital_class_robotics.svg": svg("#233e8c", "#4566bb", M_ROBOT),
    "photos/website/digital_class_library.svg": svg("#1f3676", "#3d5fae", M_BOOK),
    "photos/website/classroom_digital.svg": svg("#1e3a8a", "#3b5bb5", M_BOARD),
    "photos/website/classroom_physics.svg": svg("#185a8c", "#2f7fb5", M_FLASK, "#7ec8e3"),
    "photos/website/classroom_advanced.svg": svg("#233e8c", "#4566bb", M_CAP),
    "photos/website/classroom_ict.svg": svg("#0f5b78", "#2a87a8", M_LAPTOP, "#7ec8e3"),
    "photos/website/classroom_ict_enabled.svg": svg("#1f3676", "#3d5fae", M_TABLET),
    "photos/website/classroom_interactive.svg": svg("#3a2f6e", "#5a4fa0", M_POINTER),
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
home.stats_heading = "Sunrise at a glance"
home.stats_body = "Numbers we are proud of — updated every session."
home.about_eyebrow = "About Our School"
home.about_heading = "A tradition of excellence since 1989"
home.about_body = (
    "From a single classroom block to two thriving campuses, Sunrise Model "
    "School has grown with one goal: helping every student discover their "
    "strengths and reach higher."
)
home.about_cta_label = "Read more about us"
home.about_cta_url = "/about"
home.about_image = "photos/website/about.svg"
home.message_teaser_heading = "Words from our leaders"
home.message_teaser_cta_label = "Read full message"
home.message_teaser_cta_url = "/messages"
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
home.admission_heading = "Admission open — session 2027"
home.admission_body = (
    "Limited seats from playgroup to class XI. Read the requirements, then "
    "apply online or collect a brochure from the campus office."
)
home.features_heading = "Why families choose Sunrise"
home.features_body = "The things parents notice first — and students feel every day."
home.notice_board_heading = "Notice & Events"
home.notice_board_body = "School notices and upcoming events, published by the office."
home.notice_board_limit = 6
home.testimonials_heading = "What our parents say"
home.testimonials_body = "Words from families who walk these corridors every day."
home.faq_heading = "Frequently asked questions"
home.faq_body = "Admission, fees and transport — answered in one place."
home.save()

HeroSlide.objects.all().delete()
HeroSlide.objects.bulk_create([
    HeroSlide(image="photos/website/hero_1.svg", eyebrow="Inspiring Young Minds",
              title="Sunrise Model School",
              subtitle="Nurturing curious minds for 35 years — from playgroup to higher secondary.",
              cta_label="Explore Admissions", cta_url="/admission",
              secondary_cta_label="Our Programs", secondary_cta_url="/digital-class", sort_order=0),
    HeroSlide(image="photos/website/hero_2.svg", eyebrow="Beyond the Classroom",
              title="Knowledge that travels far",
              subtitle="A library, labs and clubs that turn classroom lessons into lifelong skills.",
              cta_label="Our Programs", cta_url="/digital-class",
              secondary_cta_label="About Us", secondary_cta_url="/about", sort_order=1),
    HeroSlide(image="photos/website/hero_3.svg", eyebrow="Where Curiosity Meets Opportunity",
              title="Science, Sport and the Arts",
              subtitle="Science fairs, Olympiad teams and a robotics studio under one roof.",
              cta_label="Visit Campus", cta_url="/contact",
              secondary_cta_label="Watch Film", secondary_cta_url="/gallery", sort_order=2),
])

SiteStat.objects.all().delete()
SiteStat.objects.bulk_create([
    SiteStat(label="Students Enrolled", value="2,400+", sort_order=0),
    SiteStat(label="Dedicated Teachers", value="120+", sort_order=1),
    SiteStat(label="Years of Excellence", value="35", sort_order=2),
    SiteStat(label="Passing Rate", value="98%", sort_order=3),
])

# Notice ticker (top strip). Inactive/empty list hides the strip entirely.
SiteNotice.objects.all().delete()
SiteNotice.objects.bulk_create([
    SiteNotice(text="Admission open for the 2027–28 session — apply now",
               url="/admission", sort_order=0),
    SiteNotice(text="Annual sports day on 12 November 2026", sort_order=1),
    SiteNotice(text="New digital classrooms now open in the Main Campus",
               url="/digital-class", sort_order=2),
])

# Why choose us cards.
SiteFeature.objects.all().delete()
SiteFeature.objects.bulk_create([
    SiteFeature(icon="👩‍🏫", title="Qualified teachers",
                body="Subject specialists with B.Ed./M.Ed. degrees and yearly training.",
                sort_order=0),
    SiteFeature(icon="💻", title="Digital classrooms",
                body="Smart boards, projector labs and a coding club in every campus.",
                sort_order=1),
    SiteFeature(icon="🛡️", title="Safe campus",
                body="Gated entry, CCTV coverage, trained staff and a full-time nurse.",
                sort_order=2),
    SiteFeature(icon="👥", title="Small class size",
                body="A maximum of 30 students per section keeps every child visible.",
                sort_order=3),
    SiteFeature(icon="🚌", title="Transport",
                body="GPS-tracked school buses cover Gulshan, Banani, Dhanmondi and Uttara.",
                sort_order=4),
    SiteFeature(icon="🎓", title="Scholarship",
                body="Merit and need-based scholarships for deserving students each year.",
                sort_order=5),
])

# Parent / student quotes.
SiteTestimonial.objects.all().delete()
SiteTestimonial.objects.bulk_create([
    SiteTestimonial(quote="The teachers know my daughter as a person, not just a roll number. "
                          "That is why we chose Sunrise.",
                    name="Nusrat Jahan", role="Parent, Class 6", sort_order=0),
    SiteTestimonial(quote="Science classes here are hands-on. I built my first robot in the "
                          "school lab in class 9.",
                    name="Tanvir Ahmed", role="Alumni, 2024 batch", sort_order=1),
    SiteTestimonial(quote="Notices reach us the same day and the office always answers. "
                          "Communication is genuinely good.",
                    name="Md. Kamrul Hasan", role="Parent, Class 3", sort_order=2),
])

# FAQ accordion.
SiteFaq.objects.all().delete()
SiteFaq.objects.bulk_create([
    SiteFaq(question="How do I apply for admission?",
            answer="Fill in the online application, upload the birth certificate and last "
                   "report card, then pay the application fee. The admission desk calls "
                   "you within three working days.", sort_order=0),
    SiteFaq(question="What are the fees?",
            answer="Session, monthly and exam fees depend on the class. Ask the office for "
                   "the current fee schedule or download it from the admission page.",
            sort_order=1),
    SiteFaq(question="Is school transport available?",
            answer="Yes. GPS-tracked buses serve Gulshan, Banani, Dhanmondi and Uttara. "
                   "Route and seat availability are confirmed at admission.", sort_order=2),
    SiteFaq(question="Can my child transfer mid-session?",
            answer="Mid-session transfers are accepted if seats are available and the "
                   "previous school issues a transfer certificate.", sort_order=3),
])

# Notice & Events rows (school-management module). Never delete existing rows:
# this is real office content, not website copy.
if not Event.objects.exists():
    from datetime import date, timedelta

    today = date.today()
    Event.objects.bulk_create([
        Event(title="Admission open for session 2027",
              description="Applications are open from playgroup to class XI. "
                          "Visit the admission desk or apply online.",
              event_date=today + timedelta(days=7), publish_date=today,
              type=Event.Type.NOTICE, audience=Event.Audience.ALL,
              status=Event.Status.PUBLISHED),
        Event(title="Annual sports day",
              description="Track and field events, march past and the house trophy. "
                          "Parents are invited to the main field.",
              event_date=today + timedelta(days=21), publish_date=today,
              location="Main Campus field", type=Event.Type.EVENT,
              audience=Event.Audience.ALL, status=Event.Status.PUBLISHED),
        Event(title="Guardian–teacher meeting",
              description="Meet the subject teachers and review the first-term report.",
              event_date=today + timedelta(days=12), publish_date=today,
              location="Respective classrooms", type=Event.Type.MEETING,
              audience=Event.Audience.PARENTS, status=Event.Status.PUBLISHED),
        Event(title="Half-yearly examination routine published",
              description="The routine is on the notice board and in the parent portal.",
              event_date=today - timedelta(days=3), publish_date=today - timedelta(days=3),
              type=Event.Type.EXAM, audience=Event.Audience.ALL,
              status=Event.Status.PUBLISHED),
        Event(title="Science fair winners announced",
              description="Congratulations to the class 9 robotics team for the district "
                          "first prize.",
              event_date=today - timedelta(days=8), publish_date=today - timedelta(days=8),
              type=Event.Type.NEWS, audience=Event.Audience.ALL,
              status=Event.Status.PUBLISHED),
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

# Home "find us" map: point at the main campus, link opens Google Maps.
home.map_heading = "Find us"
home.map_body = (
    "Visit the main campus on Gulshan Avenue — admissions desk open on "
    "weekdays from 9am to 3pm."
)
home.map_campus = Campus.objects.filter(is_main=True).first()
home.map_url = "https://maps.google.com/?q=Gulshan+Avenue+Dhaka"
home.save()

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
digi.intro = ("Digital Class is for the class of the 21st century. This solution empowers "
              "teachers to transform traditional blackboard-and-chalk classrooms into "
              "interactive sessions. The multimedia content enables teachers to better "
              "explain complex concepts, due to which students retain information for a "
              "longer period of time.")
digi.body = ("The award-winning content of the Digital Class solution has been customized "
             "to suit the syllabi offered by kindergarten to Grade 12 schools. A group of "
             "vastly experienced teachers designed this solution, so Digital Class is by "
             "the teachers, for the teachers.\n"
             "Digital Class's multimedia content — including audiovisual aids, demonstrations, "
             "simulations, rhymes, games, activity sheets, e-books and 3D interactivity — "
             "helps teachers better establish this link.\n"
             "Digital Class comes with a preloaded repository that has over 3,000 animations, "
             "10,000 self-explanatory diagrams, videos, 3D interactivity, worksheets, quizzes, "
             "e-books and several hours of experiments — all designed to make the classroom "
             "session more engaging. Digital Class is constantly upgraded with new features "
             "and content.")
digi.image = "photos/website/digi_hero.svg"
digi.video_url = ""
digi.save()

DigiClassSection.objects.all().delete()
DigiClassSection.objects.bulk_create([
    DigiClassSection(key="facility", title="Facilities & technology", sort_order=0,
                     subtitle="The boards, labs and resources that power every Digital Class session."),
    DigiClassSection(key="classroom", title="Our Digital Classrooms", sort_order=1,
                     subtitle="Six kinds of learning space, connected by one digital campus."),
])

DigiClassItem.objects.all().delete()
DigiClassItem.objects.bulk_create([
    # Facilities & technology
    DigiClassItem(title="Interactive Smart Boards", category="Smart Board", is_active=True,
                  image="photos/website/digital_class_smart_board.svg",
                  description="Every-year classrooms for I–V, all subject rooms in VI–XII.", sort_order=0),
    DigiClassItem(title="Computer Lab (60 machines)", category="Computer Lab", is_active=True,
                  image="photos/website/digital_class_computer_lab.svg",
                  description="Two labs with gigabit internet and ICT curriculum support.", sort_order=1),
    DigiClassItem(title="Robotics & Coding Club", category="Extracurricular", is_active=True,
                  image="photos/website/digital_class_robotics.svg",
                  description="Arduino starter kits for class VII+; national-level mentors.", sort_order=2),
    DigiClassItem(title="Digital Library", category="Library", is_active=True,
                  image="photos/website/digital_class_library.svg",
                  description="24,000+ e-books and past papers via the school portal.", sort_order=3),
    # Digital classrooms
    DigiClassItem(title="Digital Classroom", category="Classroom", group="classroom",
                  image="photos/website/classroom_digital.svg", sort_order=4,
                  description="Every room runs on an interactive display with cloud lesson content, "
                              "so a lesson can move from a diagram to a video in seconds."),
    DigiClassItem(title="Physics Class", category="Science", group="classroom",
                  image="photos/website/classroom_physics.svg", sort_order=5,
                  description="Virtual labs and 3D simulations let students test circuits, optics "
                              "and motion before they touch the real apparatus."),
    DigiClassItem(title="Advanced Learning Classroom", category="Senior Section", group="classroom",
                  image="photos/website/classroom_advanced.svg", sort_order=6,
                  description="Small-group sessions for senior students with recorded lessons, "
                              "past-paper practice and university admission mentoring."),
    DigiClassItem(title="ICT Classroom", category="ICT", group="classroom",
                  image="photos/website/classroom_ict.svg", sort_order=7,
                  description="A dedicated computer room where every student learns typing, office "
                              "tools, internet safety and the national ICT curriculum."),
    DigiClassItem(title="ICT-Enabled Classroom", category="ICT", group="classroom",
                  image="photos/website/classroom_ict_enabled.svg", sort_order=8,
                  description="Regular subject classes run with ICT support: digital attendance, "
                              "smart worksheets and instant quizzes on the class screen."),
    DigiClassItem(title="Interactive Classroom", category="Interactive", group="classroom",
                  image="photos/website/classroom_interactive.svg", sort_order=9,
                  description="Students respond with clickers and tablets, so live polls, quizzes "
                              "and activity sheets keep every learner involved."),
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
    "notices": SiteNotice.objects.count(),
    "features": SiteFeature.objects.count(),
    "testimonials": SiteTestimonial.objects.count(),
    "faqs": SiteFaq.objects.count(),
    "events": Event.objects.count(),
    "campuses": Campus.objects.count(), "messages": SiteMessage.objects.count(),
    "albums": GalleryAlbum.objects.count(), "gallery_images": GalleryImage.objects.count(),
    "digi_items": DigiClassItem.objects.count(), "pages": CustomPage.objects.count(),
}
print("seed complete:", counts)
