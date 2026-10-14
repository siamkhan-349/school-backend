from rest_framework import serializers

from academics.models import Section, Unit, Subject
from finance.models import Payment

from .models import Guardian, Student, StudentSubject


class UnitBriefSerializer(serializers.ModelSerializer):
    class Meta:
        model = Unit
        fields = ("public_id", "label")


class SectionBriefSerializer(serializers.ModelSerializer):
    class Meta:
        model = Section
        fields = ("public_id", "label")


class SubjectBriefSerializer(serializers.ModelSerializer):
    class Meta:
        model = Subject
        fields = ("id", "label", "category", "unit_name", "amount")


class GuardianSerializer(serializers.ModelSerializer):
    class Meta:
        model = Guardian
        fields = ("name", "phone", "phone2")


class StudentSubjectSerializer(serializers.ModelSerializer):
    subject_id = serializers.PrimaryKeyRelatedField(
        source="subject",
        queryset=Subject.objects.all(),
        write_only=True,
    )
    subject = SubjectBriefSerializer(read_only=True)

    class Meta:
        model = StudentSubject
        fields = ("id", "subject_id", "subject", "amount")
        read_only_fields = ("id",)


class PaymentBriefSerializer(serializers.ModelSerializer):
    payment_method = serializers.SerializerMethodField()

    class Meta:
        model = Payment
        fields = (
            "id",
            "receipt_number",
            "fee_type",
            "amount",
            "discount",
            "paid",
            "due",
            "status",
            "payment_date",
            "payment_method",
        )

    def get_payment_method(self, obj):
        if obj.payment_method:
            return obj.payment_method.label
        return None


class StudentSerializer(serializers.ModelSerializer):
    unit = UnitBriefSerializer(read_only=True)
    unit_id = serializers.SlugRelatedField(
        source="unit",
        slug_field="public_id",
        queryset=Unit.objects.all(),
        write_only=True,
    )
    section = SectionBriefSerializer(read_only=True)
    section_id = serializers.SlugRelatedField(
        source="section",
        slug_field="public_id",
        queryset=Section.objects.all(),
        write_only=True,
        required=False,
        allow_null=True,
    )

    gender = serializers.ChoiceField(choices=Student.Gender.choices)
    status = serializers.ChoiceField(choices=Student.Status.choices)

    guardian = GuardianSerializer(required=False, allow_null=True)
    studentsubjects = StudentSubjectSerializer(many=True, required=False)
    payments = PaymentBriefSerializer(many=True, read_only=True)

    class Meta:
        model = Student
        fields = (
            "id",
            "name",
            "gender",
            "date_of_birth",
            "phone",
            "address",
            "roll",
            "unit",
            "unit_id",
            "section",
            "section_id",
            "institute_name",
            "admission_date",
            "status",
            "total_amount",
            "paid_amount",
            "due_amount",
            "guardian",
            "studentsubjects",
            "payments",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "total_amount",
            "paid_amount",
            "due_amount",
            "payments",
            "created_at",
            "updated_at",
        )

    def _sync_subjects(self, student, subjects_data):
        if subjects_data is None:
            return
        StudentSubject.objects.filter(student=student).delete()
        for item in subjects_data:
            subject = item.get("subject")
            amount = item.get("amount") or 0
            StudentSubject.objects.create(
                student=student,
                subject=subject,
                amount=amount,
            )

    def _sync_guardian(self, student, guardian_data):
        if not guardian_data or not any(guardian_data.values()):
            return
        Guardian.objects.update_or_create(
            student=student,
            defaults=guardian_data,
        )

    def create(self, validated_data):
        subjects_data = validated_data.pop("studentsubjects", None)
        guardian_data = validated_data.pop("guardian", None)
        student = Student.objects.create(**validated_data)
        self._sync_subjects(student, subjects_data)
        self._sync_guardian(student, guardian_data)
        student.recalculate_fees()
        return student

    def update(self, instance, validated_data):
        subjects_data = validated_data.pop("studentsubjects", None)
        guardian_data = validated_data.pop("guardian", None)
        student = super().update(instance, validated_data)
        self._sync_subjects(student, subjects_data)
        self._sync_guardian(student, guardian_data)
        student.recalculate_fees()
        return student