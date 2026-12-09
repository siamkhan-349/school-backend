"""Shared DRF infrastructure matching the frontend API contract.

Every response is wrapped in an envelope::

    {"success": true, "message": "Success", "data": <payload>}

Paginated collections use::

    {"success": true, "message": "Success", "data": {
        "items": [...],
        "pagination": {"page": 1, "perPage": 20, "total": 100},
    }}
"""

import logging

from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import exception_handler

from core.object_storage import StorageUnavailable

logger = logging.getLogger(__name__)

ENVELOPE_KEYS = ("success", "message", "data")


def ok(data=None, message="Success", status=200):
    return Response({"success": True, "message": message, "data": data}, status=status)


def _is_enveloped(payload):
    return isinstance(payload, dict) and all(
        key in payload for key in ENVELOPE_KEYS
    ) and set(payload) == set(ENVELOPE_KEYS)


class EnvelopePagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = "perPage"
    max_page_size = 500

    def get_paginated_response(self, data):
        return Response(
            {
                "success": True,
                "message": "Success",
                "data": {
                    "items": data,
                    "pagination": {
                        "page": self.page.number,
                        "perPage": self.get_page_size(self.request),
                        "total": self.page.paginator.count,
                    },
                },
            }
        )


class EnvelopeMixin:
    """Wraps successful responses in the ``{success, message, data}`` envelope."""

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        if (
            response.status_code >= 200
            and response.status_code < 300
            and hasattr(response, "data")
            and not _is_enveloped(response.data)
            and not getattr(self, "raw_response", False)
        ):
            response.data = {
                "success": True,
                "message": "Success",
                "data": response.data,
            }
        return response


class RawResponseMixin:
    """Marks a view so EnvelopeMixin leaves the raw payload untouched."""

    raw_response = True


def api_exception_handler(exc, context):
    if isinstance(exc, StorageUnavailable):
        # A valid upload could not be written: disk permission, full disk,
        # missing boto3 or bad bucket credentials. Log the real cause for the
        # server operator and give the admin an actionable 503 envelope —
        # a bare HTML 500 was impossible to diagnose from the browser.
        cause = exc.__cause__ or exc
        logger.error("Media storage write failed: %s", cause, exc_info=cause)
        return Response(
            {"success": False, "message": str(exc), "errors": {}},
            status=503,
        )

    response = exception_handler(exc, context)
    if response is None:
        return None

    data = response.data
    message = ""
    errors = {}

    if isinstance(data, str):
        message = data
    elif isinstance(data, dict):
        if "detail" in data:
            detail = data["detail"]
            # `serializer.ValidationError({"detail": "..."})` comes back as
            # {"detail": ["..."]} (a list), so a plain isinstance(str) check
            # would drop the real text and report "Request failed" — exactly
            # what happened for login's "Invalid credentials." message.
            if isinstance(detail, (list, tuple)):
                first = detail[0] if detail else ""
                detail = first
            message = detail if isinstance(detail, str) else "Request failed"
            errors = {k: v for k, v in data.items() if k != "detail"}
        else:
            for key, value in data.items():
                if key == "message":
                    message = value if isinstance(value, str) else ""
                else:
                    errors[key] = value
            if not message:
                first = next(iter(errors.values()), "") if errors else ""
                if isinstance(first, (list, tuple)) and first:
                    first = first[0]
                message = first if isinstance(first, str) else "Request failed"
    else:
        message = str(data)

    if not message:
        message = "Request failed"

    response.data = {"success": False, "message": message, "errors": errors}
    return response


def as_int(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def as_float(value, default=None):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def as_date_iso(value):
    """Return ``YYYY-MM-DD`` (or empty string) from a date/datetime/None."""
    if not value:
        return ""
    if isinstance(value, str):
        return value[:10]
    iso = value.isoformat()
    return iso[:10]


def as_datetime_iso(value):
    """Return an ISO-8601 string (or empty string) from a datetime/None."""
    if not value:
        return ""
    return value.isoformat().replace("+00:00", "Z") if value.tzinfo else value.isoformat()