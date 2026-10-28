from django.contrib import admin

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
    DigiClassSection,
    GalleryAlbum,
    GalleryImage,
    HeroSlide,
    HomeContent,
    SiteMessage,
    SiteNotice,
    SiteStat,
    WebsiteConfig,
    WebsiteEmailSettings,
)

admin.site.register(
    (
        WebsiteConfig,
        HomeContent,
        AboutContent,
        AdmissionContent,
        DigiClassContent,
        ContactInfo,
        WebsiteEmailSettings,
        HeroSlide,
        SiteStat,
        SiteNotice,
        Campus,
        CommitteeMember,
        SiteMessage,
        DigiClassItem,
        DigiClassSection,
        GalleryAlbum,
        GalleryImage,
        ContactMessage,
        CustomPage,
    )
)
