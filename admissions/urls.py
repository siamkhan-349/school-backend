from django.urls import path

from .admin_views import (
    AdmissionApplicationConvertView,
    AdmissionApplicationDetailView,
    AdmissionApplicationListCreateView,
    AdmissionApplicationStatusView,
)
from .public_views import (
    AdmissionApplicationPublicView,
    AdmissionApplicationStatusCheckView,
    ApplyOptionsView,
)

urlpatterns = [
    # Public (no auth) — the Online Apply module's own surface, independent
    # of the website module.
    path("public/apply/options", ApplyOptionsView.as_view(), name="public-apply-options"),
    path(
        "public/admission-applications",
        AdmissionApplicationPublicView.as_view(),
        name="public-admission-applications",
    ),
    path(
        "public/admission-applications/status-check",
        AdmissionApplicationStatusCheckView.as_view(),
        name="public-admission-applications-status-check",
    ),
    # Office review (admin + accountant).
    path(
        "admission-applications",
        AdmissionApplicationListCreateView.as_view(),
        name="admission-applications-list",
    ),
    path(
        "admission-applications/<int:pk>",
        AdmissionApplicationDetailView.as_view(),
        name="admission-applications-detail",
    ),
    path(
        "admission-applications/<int:pk>/status",
        AdmissionApplicationStatusView.as_view(),
        name="admission-applications-status",
    ),
    path(
        "admission-applications/<int:pk>/convert",
        AdmissionApplicationConvertView.as_view(),
        name="admission-applications-convert",
    ),
]
