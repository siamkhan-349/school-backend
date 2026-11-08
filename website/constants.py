"""Shared website constants.

Fixed site navigation definition lives here so serializers, public views and
admin views can import it without a circular import (public_views imports the
serializers module, so neither can own the constant).
"""

# Nav is one level deep: a child sits inside a parent's dropdown, a parent
# may not itself be nested. Children keep their own label/path.
FIXED_NAV = [
    {"key": "home", "label": "Home", "path": "/"},
    {"key": "about", "label": "About Us", "path": "/about"},
    {"key": "committee", "label": "Managing Committee", "path": "/managing-committee"},
    {"key": "trustees", "label": "Board of Trustees", "path": "/board-of-trustees"},
    {"key": "messages", "label": "Messages", "path": "/messages"},
    {"key": "admission", "label": "Admission", "path": "/admission-info"},
    {"key": "notices", "label": "Notices", "path": "/notices"},
    {"key": "digital-class", "label": "Digital Class", "path": "/digital-class"},
    {"key": "gallery", "label": "Gallery", "path": "/gallery"},
    {"key": "contact", "label": "Contact Us", "path": "/contact"},
]

FIXED_NAV_KEYS = frozenset(item["key"] for item in FIXED_NAV)
