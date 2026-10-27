from django.contrib import admin

from .models import (
    AboutContent,
    AdmissionContent,
    Campus,
    ContactInfo,
    ContactMessage,
    CustomPage,
    DigiClassContent,
    DigiClassItem,
    GalleryAlbum,
    GalleryImage,
    HeroSlide,
    HomeContent,
    SiteMessage,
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
        Campus,
        SiteMessage,
        DigiClassItem,
        GalleryAlbum,
        GalleryImage,
        ContactMessage,
        CustomPage,
    )
)
