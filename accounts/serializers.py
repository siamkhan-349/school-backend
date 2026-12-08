from django.contrib.auth.models import update_last_login
from rest_framework import serializers
from rest_framework_simplejwt.serializers import (
    TokenObtainPairSerializer,
    TokenRefreshSerializer,
)
from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.tokens import RefreshToken

from .models import User


class UserSerializer(serializers.ModelSerializer):
    """Safe, read-only profile serializer. Never exposes credentials."""

    # The signed-in teacher/staff member's photo, so the top-right account
    # menu and the profile page can show the same image as the admin list.
    # Empty for roles with no linked staff record.
    photoUrl = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = (
            "id",
            "public_id",
            "username",
            "name",
            "role",
            "phone",
            "status",
            "photoUrl",
            "table_page_size",
            "last_login",
            "created_at",
            "updated_at",
        )
        read_only_fields = fields

    def get_photoUrl(self, obj):
        from core.photos import photo_url
        from staff.models import Teacher

        photo = (
            Teacher.objects.filter(user=obj)
            .values_list("photo", flat=True)
            .first()
        )
        return photo_url(photo or "")


class TablePreferenceSerializer(serializers.ModelSerializer):
    """Writable view of the single UI preference we persist.

    Separate from ``UserSerializer`` on purpose: that one is entirely
    read-only, and it stays that way. This one is the only place a client can
    write a user field, and it exposes exactly one field, so a future mistake
    cannot turn the profile endpoint into a mass-assignment hole.

    No explicit validator is needed: ``choices`` on the model field makes
    ModelSerializer reject anything outside the offered sizes.
    """

    class Meta:
        model = User
        fields = ("table_page_size",)


class LoginSerializer(TokenObtainPairSerializer):
    """Validates credentials and active status, returns tokens + user."""

    default_error_messages = {
        "no_active_account": "Invalid credentials.",
        "inactive_status": (
            "Your account is disabled. Please contact the administrator."
        ),
    }

    def validate(self, attrs):
        # The login box takes one identifier, but users know themselves by
        # either their username (emails for seeded demo accounts) or their
        # phone number (what the login page's own demo hints show for the
        # teacher and parent). Looking at only `username` turned those hints
        # into credentials that can never work, so resolve both here. The
        # phone comparison mirrors ChangePasswordView's lookup.
        from .frontend_views import normalize_phone

        identifier = str(attrs.get(self.username_field) or "").strip()
        password = attrs.get("password")

        user = User.objects.filter(username__iexact=identifier).first()
        if user is None:
            user = User.objects.filter(phone__iexact=identifier).first()
        if user is None:
            digits = normalize_phone(identifier)
            if digits:
                # A number can sit on two logins (a teacher whose own child
                # shares the guardian phone). Prefer the account whose
                # username IS the digits — the auto-created convention —
                # then the oldest row, so a phone sign-in is deterministic
                # rather than name-ordering luck.
                qs = User.objects.filter(phone__iexact=digits).order_by("created_at", "pk")
                user = qs.filter(username__iexact=digits).first() or qs.first()

        if user is None or not user.check_password(password):
            raise serializers.ValidationError(
                {"detail": self.error_messages["no_active_account"]}
            )

        if not user.is_active or user.status != User.Status.ACTIVE:
            raise serializers.ValidationError(
                {"detail": self.error_messages["inactive_status"]}
            )

        if api_settings.UPDATE_LAST_LOGIN:
            update_last_login(None, user)

        data = {}
        refresh = RefreshToken.for_user(user)
        data["refresh"] = str(refresh)
        data["access"] = str(refresh.access_token)

        data["user"] = UserSerializer(user).data
        return data


class RefreshSerializer(TokenRefreshSerializer):
    def validate(self, attrs):
        # Grab the user id before rotation blacklists this token.
        incoming = RefreshToken(attrs["refresh"])
        user_id = incoming.payload.get(api_settings.USER_ID_CLAIM)

        data = super().validate(attrs)

        user = User.objects.filter(pk=user_id).first()
        if user is not None:
            data["user"] = UserSerializer(user).data
        return data