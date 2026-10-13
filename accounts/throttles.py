from rest_framework.throttling import AnonRateThrottle


class LoginRateThrottle(AnonRateThrottle):
    """Tighter throttle for the public login endpoint."""

    scope = "login"