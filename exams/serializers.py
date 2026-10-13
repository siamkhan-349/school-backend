from rest_framework import serializers

from .models import OmrMark, ResultEntry


class ResultEntrySerializer(serializers.ModelSerializer):
    exam_name = serializers.CharField(source="result.exam_name", read_only=True)
    exam_date = serializers.DateField(source="result.exam_date", read_only=True)
    subject_name = serializers.CharField(source="result.subject_name", read_only=True)
    total_marks = serializers.DecimalField(
        source="result.total_marks", max_digits=8, decimal_places=2, read_only=True
    )
    pass_marks = serializers.DecimalField(
        source="result.pass_marks", max_digits=8, decimal_places=2, read_only=True
    )
    status = serializers.CharField(source="result.status", read_only=True)
    passed = serializers.SerializerMethodField()

    class Meta:
        model = ResultEntry
        fields = (
            "id",
            "exam_name",
            "exam_date",
            "subject_name",
            "total_marks",
            "pass_marks",
            "mcq_marks",
            "written_marks",
            "marks_obtained",
            "passed",
            "status",
            "remarks",
        )

    def get_passed(self, obj):
        if obj.result.pass_marks and obj.result.pass_marks > 0:
            return obj.marks_obtained >= obj.result.pass_marks
        return None


class OmrMarkSerializer(serializers.ModelSerializer):
    # A refused scan shares this row, so the exam it names is not always there
    # to be read off. Each field answers for the missing relation rather than
    # raising on it.
    exam_name = serializers.SerializerMethodField()
    exam_date = serializers.SerializerMethodField()
    subject = serializers.SerializerMethodField()
    type = serializers.SerializerMethodField()
    exam_status = serializers.SerializerMethodField()

    class Meta:
        model = OmrMark
        fields = (
            "id",
            "exam_name",
            "exam_date",
            "subject",
            "type",
            "exam_status",
            "question_set",
            "roll",
            "student_name",
            "correct_count",
            "wrong_count",
            "skipped_count",
            "marks_obtained",
            "total_marks",
            "grade",
        )

    @staticmethod
    def _exam_field(obj, name):
        return getattr(obj.exam, name) if obj.exam_id else None

    def get_exam_name(self, obj):
        return self._exam_field(obj, "exam_name")

    def get_exam_date(self, obj):
        return self._exam_field(obj, "exam_date")

    def get_subject(self, obj):
        return self._exam_field(obj, "subject")

    def get_type(self, obj):
        return self._exam_field(obj, "type")

    def get_exam_status(self, obj):
        return self._exam_field(obj, "status")