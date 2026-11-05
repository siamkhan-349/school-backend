"""Website routes — /public/* (AllowAny) and /website/* (super admin).

Included at the site root from config/api_urls.py.
"""

from django.urls import path

from .admin_views import (
    AboutContentView,
    AdmissionContentView,
    AlbumView,
    AlbumWriteView,
    CampusDetailView,
    CampusView,
    CommitteeDetailView,
    CommitteeView,
    ContactInfoView,
    DigiClassContentView,
    DigiItemDetailView,
    DigiItemView,
    DigiSectionDetailView,
    DigiSectionView,
    EmailSettingsView,
    EmailTestView,
    FaqDetailView,
    FaqView,
    FeatureDetailView,
    FeatureView,
    GalleryImageDetailView,
    GalleryImageUploadView,
    HomeContentView,
    InboxDetailView,
    InboxView,
    MessageDetailView,
    MessagesView,
    NoticeDetailView,
    NoticeView,
    NewsEventDetailView,
    NewsEventView,
    PageCopyView,
    PageDetailView,
    PagesView,
    SliderDetailView,
    SliderView,
    SlideOrderView,
    StatDetailView,
    StatView,
    TestimonialDetailView,
    TestimonialView,
    TrusteeDetailView,
    TrusteeView,
    WebsiteConfigView,
    WebsiteUploadFileView,
    WebsiteUploadView,
)
from .public_views import SiteContactView, SitePublicEventView, SitePublicTrusteeView, SitePublicView
from .seo_views import robots_txt, sitemap_xml

urlpatterns = [
    # Public (no auth)
    path("public/site", SitePublicView.as_view(), name="public-site"),
    path("public/events", SitePublicEventView.as_view(), name="public-events"),
    path("public/trustees/<slug:slug>", SitePublicTrusteeView.as_view(), name="public-trustee"),
    path("public/contact", SiteContactView.as_view(), name="public-contact"),
    # SEO surface — crawler-facing, no auth, plain text/XML (spec §12)
    path("sitemap.xml", sitemap_xml, name="public-sitemap"),
    path("robots.txt", robots_txt, name="public-robots"),
    # Config
    path("website/config", WebsiteConfigView.as_view(), name="website-config"),
    # Home
    path("website/home", HomeContentView.as_view(), name="website-home"),
    path("website/slides", SliderView.as_view(), name="website-slides"),
    path("website/slides/<int:pk>", SliderDetailView.as_view(), name="website-slide-detail"),
    path("website/slides/order", SlideOrderView.as_view(), name="website-slide-order"),
    path("website/stats", StatView.as_view(), name="website-stats"),
    path("website/stats/<int:pk>", StatDetailView.as_view(), name="website-stat-detail"),
    path("website/notices", NoticeView.as_view(), name="website-notices"),
    path("website/notices/<int:pk>", NoticeDetailView.as_view(), name="website-notice-detail"),
    # News & events board — the public /notices page is fed exclusively by
    # these rows; the school-management events module stays internal.
    path("website/news-events", NewsEventView.as_view(), name="website-news-events"),
    path(
        "website/news-events/<int:pk>",
        NewsEventDetailView.as_view(),
        name="website-news-event-detail",
    ),
    path("website/features", FeatureView.as_view(), name="website-features"),
    path("website/features/<int:pk>", FeatureDetailView.as_view(), name="website-feature-detail"),
    path("website/testimonials", TestimonialView.as_view(), name="website-testimonials"),
    path("website/testimonials/<int:pk>", TestimonialDetailView.as_view(), name="website-testimonial-detail"),
    path("website/faq", FaqView.as_view(), name="website-faq"),
    path("website/faq/<int:pk>", FaqDetailView.as_view(), name="website-faq-detail"),
    path("website/campuses", CampusView.as_view(), name="website-campuses"),
    path("website/campuses/<int:pk>", CampusDetailView.as_view(), name="website-campus-detail"),
    # Managing committee
    path("website/committee", CommitteeView.as_view(), name="website-committee"),
    path(
        "website/committee/<int:pk>",
        CommitteeDetailView.as_view(),
        name="website-committee-detail",
    ),
    # Board of Trustees — separate from the managing committee, own CRUD.
    path("website/trustees", TrusteeView.as_view(), name="website-trustees"),
    path(
        "website/trustees/<int:pk>",
        TrusteeDetailView.as_view(),
        name="website-trustee-detail",
    ),
    # About / messages / admission
    path("website/about", AboutContentView.as_view(), name="website-about"),
    path("website/messages", MessagesView.as_view(), name="website-messages"),
    path("website/messages/<int:pk>", MessageDetailView.as_view(), name="website-message-detail"),
    # Shared hero-copy fields for /notices /gallery /messages /committee /contact
    path("website/page-copy", PageCopyView.as_view(), name="website-page-copy"),
    path("website/admission", AdmissionContentView.as_view(), name="website-admission"),
    # Digital class
    path("website/digi-class", DigiClassContentView.as_view(), name="website-digi-class"),
    path("website/digi-class/items", DigiItemView.as_view(), name="website-digi-items"),
    path("website/digi-class/items/<int:pk>", DigiItemDetailView.as_view(), name="website-digi-item-detail"),
    path("website/digi-class/sections", DigiSectionView.as_view(), name="website-digi-sections"),
    path("website/digi-class/sections/<int:pk>", DigiSectionDetailView.as_view(), name="website-digi-section-detail"),
    # Gallery
    path("website/albums", AlbumView.as_view(), name="website-albums"),
    path("website/albums/<int:pk>", AlbumWriteView.as_view(), name="website-album-detail"),
    path("website/albums/<int:album_id>/images", GalleryImageUploadView.as_view(), name="website-album-images"),
    path(
        "website/albums/<int:album_id>/images/<int:img_id>",
        GalleryImageDetailView.as_view(),
        name="website-album-image-detail",
    ),
    # Contact / inbox / email
    path("website/contact", ContactInfoView.as_view(), name="website-contact"),
    path("website/inbox", InboxView.as_view(), name="website-inbox"),
    path("website/inbox/<int:pk>", InboxDetailView.as_view(), name="website-inbox-detail"),
    path("website/email", EmailSettingsView.as_view(), name="website-email"),
    path("website/email/test", EmailTestView.as_view(), name="website-email-test"),
    # Custom pages
    path("website/pages", PagesView.as_view(), name="website-pages"),
    path("website/pages/<int:pk>", PageDetailView.as_view(), name="website-page-detail"),
    # Uploads
    path("website/upload", WebsiteUploadView.as_view(), name="website-upload"),
    path("website/upload/file", WebsiteUploadFileView.as_view(), name="website-upload-file"),
]
