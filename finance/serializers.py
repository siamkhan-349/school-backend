from rest_framework import serializers

from core.models import PaymentMethod

from .models import Payment


class PaymentMethodBriefSerializer(serializers.ModelSerializer):
    class Meta:
        model = PaymentMethod
        fields = ("id", "label", "type")


class PaymentSerializer(serializers.ModelSerializer):
    fee_type = serializers.ChoiceField(
        choices=Payment.FeeType.choices, default=Payment.FeeType.MONTHLY
    )
    status = serializers.ChoiceField(
        choices=Payment.Status.choices, default=Payment.Status.PENDING
    )
    payment_method = PaymentMethodBriefSerializer(read_only=True)
    payment_method_id = serializers.PrimaryKeyRelatedField(
        source="payment_method",
        queryset=PaymentMethod.objects.filter(enabled=True),
        write_only=True,
        required=False,
        allow_null=True,
    )
    receipt_number = serializers.CharField(
        required=False, allow_blank=True, allow_null=True
    )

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
            "payment_method",
            "payment_method_id",
            "payment_date",
            "collector_name",
            "notes",
            "created_at",
        )
        read_only_fields = ("id", "due", "created_at")

    def validate(self, attrs):
        attrs = super().validate(attrs)
        receipt = attrs.get("receipt_number")
        if receipt:
            if Payment.objects.filter(
                receipt_number=receipt
            ).exclude(pk=self.instance.pk if self.instance else None).exists():
                raise serializers.ValidationError(
                    {"receipt_number": "This receipt number is already in use."}
                )
        amount = attrs.get("amount", 0)
        discount = attrs.get("discount", 0)
        paid = attrs.get("paid", 0)
        attrs["due"] = amount - discount - paid
        return attrs

    def create(self, validated_data):
        if not validated_data.get("receipt_number"):
            import uuid

            from core.schooltime import local_today

            payment_date = validated_data.get("payment_date") or local_today()
            validated_data["receipt_number"] = (
                f"RCPT-{payment_date:%Y%m%d}-{uuid.uuid4().hex[:6].upper()}"
            )
        return super().create(validated_data)