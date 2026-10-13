from rest_framework import serializers

from .models import Routine


class RoutineSerializer(serializers.ModelSerializer):
    unit = serializers.SlugRelatedField(
        slug_field="label", read_only=True
    )
    batch = serializers.SlugRelatedField(slug_field="label", read_only=True)
    subject = serializers.SlugRelatedField(slug_field="label", read_only=True)
    teacher = serializers.SlugRelatedField(
        slug_field="name", read_only=True
    )

    class Meta:
        model = Routine
        fields = (
            "id",
            "unit",
            "batch",
            "subject",
            "teacher",
            "day",
            "start_time",
            "end_time",
            "room",
            "title",
            "routine_type",
            "status",
        )