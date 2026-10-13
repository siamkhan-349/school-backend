from rest_framework import serializers

from academics.models import Batch, Unit

from .models import StudentAttendance


class StudentAttendanceSerializer(serializers.ModelSerializer):
    student_name = serializers.CharField(source="student.name", read_only=True)
    unit = serializers.SlugRelatedField(
        slug_field="label", read_only=True
    )
    batch = serializers.SlugRelatedField(slug_field="label", read_only=True)
    status = serializers.ChoiceField(choices=StudentAttendance.Status.choices)

    class Meta:
        model = StudentAttendance
        fields = (
            "id",
            "student_name",
            "unit",
            "batch",
            "date",
            "status",
        )
        read_only_fields = (
            "id",
            "student_name",
            "unit",
            "batch",
        )