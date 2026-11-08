"""SEO surface (spec §12, phase 1): ``GET /sitemap.xml`` + ``GET /robots.txt``.

Plain Django views (not DRF) — these are consumed by crawlers, not the SPA:
they answer XML / text with no auth, no enveloped JSON and no throttle.
Content is derived from the same rules as the public site:

* Module off **or** site unpublished → sitemap 404 and ``robots.txt``
  disallows everything (the site simply does not exist yet).
* Live → fixed page paths + published custom pages, and the robots file
  points crawlers at the sitemap.

Absolute URLs use the request's own scheme + host, which is correct on the
VPS/cPanel deployment behind a reverse proxy (Forwarded already resolved by
``SECURE_PROXY_SSL_HEADER`` in Django's host normalisation).
"""

from django.http import HttpResponse, HttpResponseNotFound

from core.frontend_views import module_enabled

from .models import CustomPage, WebsiteConfig

FIXED_SITEMAP_PATHS = [
    "/about",
    "/managing-committee",
    "/board-of-trustees",
    "/messages",
    "/admission-info",
    "/notices",
    "/digital-class",
    "/gallery",
    "/contact",
]


def _absolute_base(request):
    scheme = "https" if request.is_secure() else "http"
    return f"{scheme}://{request.get_host()}"


def _site_is_live():
    if not module_enabled("website"):
        return False
    config = WebsiteConfig.objects.filter(pk=1).first()
    return bool(config and config.is_published)


def robots_txt(request):
    """``GET /robots.txt`` — always answers, gates on live state."""
    if _site_is_live():
        body = "User-agent: *\nAllow: /\n\nSitemap: %s/sitemap.xml\n" % _absolute_base(request)
    else:
        body = "User-agent: *\nDisallow: /\n"
    response = HttpResponse(body, content_type="text/plain; charset=utf-8")
    response["Cache-Control"] = "public, max-age=300"
    return response


def sitemap_xml(request):
    """``GET /sitemap.xml`` — fixed pages + published custom pages with weights."""
    if not _site_is_live():
        return HttpResponseNotFound("Sitemap unavailable\n")

    base = _absolute_base(request)
    entries = [
        {"loc": f"{base}/", "priority": "1.0", "changefreq": "weekly"},
    ]
    for path in FIXED_SITEMAP_PATHS:
        entries.append({"loc": f"{base}{path}", "priority": "0.8", "changefreq": "monthly"})
    for page in CustomPage.objects.filter(is_published=True).order_by("sort_order", "id"):
        entries.append(
            {
                "loc": f"{base}/{page.slug}",
                "priority": "0.5",
                "changefreq": "monthly",
            }
        )

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ]
    for entry in entries:
        lines.append("  <url>")
        lines.append(f"    <loc>{entry['loc']}</loc>")
        lines.append(f"    <changefreq>{entry['changefreq']}</changefreq>")
        lines.append(f"    <priority>{entry['priority']}</priority>")
        lines.append("  </url>")
    lines.append("</urlset>")
    response = HttpResponse("\n".join(lines) + "\n", content_type="application/xml")
    response["Cache-Control"] = "public, max-age=300"
    return response
