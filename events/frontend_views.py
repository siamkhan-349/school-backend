"""Frontend-facing events API (bare routes, envelope-wrapped)."""

from datetime import date

from django.db.models import Q
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.status import HTTP_400_BAD_REQUEST
from rest_framework.views import APIView
from rest_framework.viewsets import ModelViewSet

from core.api import EnvelopeMixin, as_datetime_iso, ok
from core.permissions import ModuleGatePermission
from core.schooltime import local_today
from students.permissions import MANAGEMENT_ROLES, IsManagementStaffOrReadOnly
from website.uploads import save_image

from .models import Event


class EventFrontSerializer(serializers.Serializer):
    id = serializers.SerializerMethodField()
    title = serializers.CharField()
    description = serializers.CharField()
    eventDate = serializers.DateField(source="event_date", format="%Y-%m-%d")
    publishDate = serializers.DateField(source="publish_date", required=False, allow_null=True, format="%Y-%m-%d")
    type = serializers.CharField()
    location = serializers.CharField()
    imageUrl = serializers.CharField(source="image", required=False, allow_blank=True)
    audience = serializers.CharField()
    status = serializers.CharField()
    createdAt = serializers.SerializerMethodField()
    updatedAt = serializers.SerializerMethodField()

    def get_id(self, obj):
        return str(obj.pk)

    def get_createdAt(self, obj):
        return as_datetime_iso(obj.created_at)

    def get_updatedAt(self, obj):
        return as_datetime_iso(obj.updated_at)


def apply_event_filters(qs, params):
    search = params.get("search")
    if search:
        qs = qs.filter(Q(title__icontains=search) | Q(description__icontains=search))
    if params.get("status"):
        qs = qs.filter(status=params["status"])
    if params.get("audience"):
        qs = qs.filter(audience=params["audience"])
    if params.get("type"):
        qs = qs.filter(type=params["type"])
    return qs.order_by("event_date")


class EventViewSet(EnvelopeMixin, ModelViewSet):
    queryset = Event.objects.all()
    serializer_class = EventFrontSerializer
    lookup_field = "pk"
    pagination_class = None
    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    def get_queryset(self):
        qs = self.queryset.all()
        user = self.request.user
        # Drafts and archived rows are the office's working set; the notice
        # boards only ever show published notices. Filtered here rather than
        # in each client because "the board shows published notices" is a
        # server contract, not a rendering choice.
        if not (user and user.is_authenticated and user.role in MANAGEMENT_ROLES):
            qs = qs.filter(status=Event.Status.PUBLISHED)
        return apply_event_filters(qs, self.request.query_params)

    def list(self, request, *args, **kwargs):
        return ok(
            EventFrontSerializer(self.get_queryset(), many=True).data,
            message="Events retrieved",
        )

    def create(self, request, *args, **kwargs):
        payload = request.data
        # `students` used to be an audience value; the school has no student
        # panel (guardians carry it), so it is gone from the model — and with
        # it any way to store it, here or on edit.
        audience = payload.get("audience", Event.Audience.ALL)
        if audience not in Event.Audience.values:
            return Response(
                {"success": False, "message": "Unknown audience.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        event = Event.objects.create(
            title=payload.get("title", ""),
            description=payload.get("description", ""),
            event_date=payload.get("eventDate") or local_today(),
            publish_date=payload.get("publishDate"),
            type=payload.get("type", Event.Type.NOTICE),
            location=payload.get("location", ""),
            image=payload.get("imageUrl", "") or "",
            audience=audience,
            status=payload.get("status", Event.Status.DRAFT),
        )
        return ok(EventFrontSerializer(event).data, message="Event created", status=201)

    def update(self, request, *args, **kwargs):
        event = self.get_object()
        payload = request.data
        if "audience" in payload and payload["audience"] not in Event.Audience.values:
            return Response(
                {"success": False, "message": "Unknown audience.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        mapline = {
            "title": "title",
            "description": "description",
            "eventDate": "event_date",
            "publishDate": "publish_date",
            "type": "type",
            "location": "location",
            "imageUrl": "image",
            "audience": "audience",
            "status": "status",
        }
        for key, attr in mapline.items():
            if key in payload:
                setattr(event, attr, payload[key])
        # Publishing through the status field (the UI's path) must stamp the
        # publish date exactly like the dedicated publish action does, or the
        # same button leaves different data behind depending on which endpoint
        # the client happened to call.
        if payload.get("status") == Event.Status.PUBLISHED and "publishDate" not in payload:
            event.publish_date = local_today()
        event.save()
        return ok(EventFrontSerializer(event).data, message="Event updated")

    def destroy(self, request, *args, **kwargs):
        event = self.get_object()
        event.delete()
        return ok(None, message="Event deleted")


class EventImageView(EnvelopeMixin, APIView):
    """``POST /events/image`` — multipart image upload for a Notice & Event.

    The client uploads here first, then stores the returned ``path`` as
    ``imageUrl`` on the event (upload and save stay separate). Stored under
    ``photos/news/`` by the shared website pipeline.
    """

    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    def post(self, request):
        uploaded = request.FILES.get("file") or request.FILES.get("image")
        if uploaded is None:
            return Response(
                {"success": False, "message": "No image uploaded.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        try:
            path = save_image(uploaded, "news", request.data.get("name") or uploaded.name)
        except ValueError as exc:
            return Response(
                {"success": False, "message": str(exc), "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        from core.photos import photo_url

        return ok({"path": path, "url": photo_url(path)}, message="Image uploaded", status=201)