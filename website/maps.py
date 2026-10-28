"""Turn Google Maps share links into iframe-embeddable URLs.

Google's short links (``maps.app.goo.gl``, ``goo.gl/maps``) and place pages
are share pages, not embeds — an ``<iframe>`` pointed at them stays blank.
Those links do carry the pin coordinates (``!3d<lat>!4d<lng>`` or
``@<lat>,<lng>``), so we extract them and build the classic
``output=embed`` URL instead.

Everything here is best-effort: when the network is unavailable the caller
falls back to an address-based embed.
"""

import re
import urllib.error
import urllib.request
from urllib.parse import parse_qs, quote_plus, urlparse

EMBED_BASE = "https://maps.google.com/maps?q="
DEFAULT_TIMEOUT = 6

# ``!3d<lat>!4d<lng>`` in a /maps/place/ URL is the pin itself.
_PIN_RE = re.compile(r"!3d(-?\d+(?:\.\d+)?)!4d(-?\d+(?:\.\d+)?)")
# The ``@lat,lng,17z`` segment is the viewport centre.
_AT_RE = re.compile(r"@(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)")
# ``?q=23.8,90.3`` on an older share link.
_QUERY_PAIR_RE = re.compile(r"[?&]q=(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)")


def _embed_with_coords(lat: str, lng: str) -> str:
    return f"{EMBED_BASE}{lat},{lng}&z=17&output=embed"


def _embed_with_query(query: str) -> str:
    return f"{EMBED_BASE}{quote_plus(query)}&output=embed"


def _coords(url: str):
    for pattern in (_PIN_RE, _AT_RE, _QUERY_PAIR_RE):
        match = pattern.search(url)
        if match:
            return match.group(1), match.group(2)
    return None


def _is_google_maps(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host == "goo.gl" or host.endswith(".goo.gl") or host.endswith("google.com")


def _follow(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=DEFAULT_TIMEOUT) as response:
        return response.geturl()


def resolve_map_embed(url: str) -> str:
    """Embeddable iframe ``src`` for a pasted Google Maps URL ("" if none)."""
    text = str(url or "").strip()
    if not text.lower().startswith(("http://", "https://")):
        return ""
    if "/maps/embed" in text:
        return text
    if not _is_google_maps(text):
        return ""

    # Coordinates or a text query are already in the link: no network needed.
    embed = _embed_from_url(text)
    if embed:
        return embed

    # Short share links (maps.app.goo.gl/…) only reveal the place after a
    # redirect. Best-effort: any failure falls back to the address embed.
    try:
        target = _follow(text)
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return ""
    return _embed_from_url(target)


def _embed_from_url(url: str) -> str:
    coords = _coords(url)
    if coords:
        return _embed_with_coords(*coords)
    parsed = parse_qs(urlparse(url).query)
    query = (parsed.get("q") or parsed.get("query") or [""])[0].strip()
    # A nested URL in ``q`` is a share link, not a search term.
    if query and not query.lower().startswith("http"):
        return _embed_with_query(query)
    return ""
