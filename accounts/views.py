from rest_framework import generics, permissions, response, status
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenRefreshView

from .serializers import (
    LoginSerializer,
    RefreshSerializer,
    TablePreferenceSerializer,
    UserSerializer,
)
from .throttles import LoginRateThrottle


class LoginView(generics.GenericAPIView):
    """POST /api/auth/login/  →  { refresh, access, user }"""

    serializer_class = LoginSerializer
    permission_classes = (permissions.AllowAny,)
    throttle_classes = (LoginRateThrottle,)
    authentication_classes = ()

    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return response.Response(serializer.validated_data)


class RefreshView(TokenRefreshView):
    """POST /api/auth/refresh/  →  rotated { access, refresh, user }"""

    serializer_class = RefreshSerializer
    permission_classes = (permissions.AllowAny,)
    throttle_classes = (LoginRateThrottle,)
    authentication_classes = ()


class LogoutView(generics.GenericAPIView):
    """POST /api/auth/logout/  →  blacklists the given refresh token."""

    permission_classes = (permissions.IsAuthenticated,)

    def post(self, request, *args, **kwargs):
        refresh = request.data.get("refresh")
        if not refresh:
            return response.Response(
                {"detail": "Refresh token is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            RefreshToken(refresh).blacklist()
        except TokenError:
            return response.Response(
                {"detail": "Invalid or expired refresh token."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return response.Response(status=status.HTTP_204_NO_CONTENT)


class MeView(generics.RetrieveAPIView):
    """GET /api/auth/me/  →  profile of the authenticated user."""

    serializer_class = UserSerializer
    permission_classes = (permissions.IsAuthenticated,)

    def get_object(self):
        return self.request.user


class TablePreferenceView(generics.UpdateAPIView):
    """PATCH /api/auth/me/preferences/  →  persist the rows-per-page choice.

    Deliberately its own endpoint rather than a writable ``MeView``. The
    profile read stays read-only, and the only thing a client can change about
    itself is one cosmetic preference.
    """

    serializer_class = TablePreferenceSerializer
    permission_classes = (permissions.IsAuthenticated,)
    http_method_names = ["patch", "head", "options"]

    def get_object(self):
        return self.request.user