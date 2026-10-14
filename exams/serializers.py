from rest_framework import serializers

from .models import ResultEntry


class ResultEntrySerializer(serializers.ModelSerializer):
    exam_name = serializers.CharField(source="exam.name", read_only=True)
    exam_date = serializers.DateField(source="exam.exam_date", read_only=True)
    full_marks = serializers.DecimalField(
        source="exam.full_marks", max_digits=8, decimal_places=2, read_only=True
    )
    pass_marks = serializers.DecimalField(
        source="exam.pass_marks", max_digits=8, decimal_places=2, read_only=True
    )
    status = serializers.CharField(source="exam.status", read_only=True)
    passed = serializers.SerializerMethodField()

    class Meta:
        model = ResultEntry
        fields = (
            "id",
            "exam_name",
            "exam_date",
            "subject_name",
            "full_marks",
            "pass_marks",
            "cq_marks",
            "mcq_marks",
            "marks_obtained",
            "passed",
            "status",
            "absent",
        )

    def get_passed(self, obj):
        if obj.absent:
            return False
        if obj.subject_id:
            sub = obj.subject
            total = float(obj.marks_obtained or 0)
            if float(sub.full_marks or 0) <= 0:
                return True
            return total >= float(sub.pass_marks or 0)
        if obj.exam.pass_marks and obj.exam.pass_marks > 0:
            return obj.marks_obtained >= obj.exam.pass_marks
        return None
