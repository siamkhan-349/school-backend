"""Frontend-facing events API (bare routes, envelope-wrapped)."""

from datetime import date

from django.db.models import Q
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.status import HTTP_400_BAD_REQUEST
from rest_framework.viewsets import ModelViewSet

from core.api import EnvelopeMixin, as_datetime_iso, ok
from core.permissions import ModuleGatePermission
from students.permissions import IsManagementStaffOrReadOnly

from .models import Event


class EventFrontSerializer(serializers.Serializer):
    id = serializers.SerializerMethodField()
    title = serializers.CharField()
    description = serializers.CharField()
    eventDate = serializers.DateField(source="event_date", format="%Y-%m-%d")
    publishDate = serializers.DateField(source="publish_date", required=False, allow_null=True, format="%Y-%m-%d")
    type = serializers.CharField()
    location = serializers.CharField()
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
        return apply_event_filters(self.queryset.all(), self.request.query_params)

    def list(self, request, *args, **kwargs):
        return ok(
            EventFrontSerializer(self.get_queryset(), many=True).data,
            message="Events retrieved",
        )

    def create(self, request, *args, **kwargs):
        payload = request.data
        event = Event.objects.create(
            title=payload.get("title", ""),
            description=payload.get("description", ""),
            event_date=payload.get("eventDate") or date.today(),
            publish_date=payload.get("publishDate"),
            type=payload.get("type", Event.Type.NOTICE),
            location=payload.get("location", ""),
            audience=payload.get("audience", Event.Audience.ALL),
            status=payload.get("status", Event.Status.DRAFT),
        )
        return ok(EventFrontSerializer(event).data, message="Event created", status=201)

    def update(self, request, *args, **kwargs):
        event = self.get_object()
        payload = request.data
        mapline = {
            "title": "title",
            "description": "description",
            "eventDate": "event_date",
            "publishDate": "publish_date",
            "type": "type",
            "location": "location",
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
            event.publish_date = date.today()
        event.save()
        return ok(EventFrontSerializer(event).data, message="Event updated")

    def destroy(self, request, *args, **kwargs):
        event = self.get_object()
        event.delete()
        return ok(None, message="Event deleted")

    def publish(self, request, *args, **kwargs):
        event = self.get_object()
        event.status = Event.Status.PUBLISHED
        event.publish_date = date.today()
        event.save()
        return ok(EventFrontSerializer(event).data, message="Event published")

    def archive(self, request, *args, **kwargs):
        event = self.get_object()
        event.status = Event.Status.ARCHIVED
        event.save()
        return ok(EventFrontSerializer(event).data, message="Event archived")


class EventPublicListView(EnvelopeMixin, ModelViewSet):
    http_method_names = ["get"]
    serializer_class = EventFrontSerializer
    pagination_class = None
    lookup_field = "pk"

    def get_queryset(self):
        return Event.objects.filter(status=Event.Status.PUBLISHED).order_by("event_date")

    def list(self, request, *args, **kwargs):
        return ok(
            EventFrontSerializer(self.get_queryset(), many=True).data,
            message="Published events retrieved",
        )