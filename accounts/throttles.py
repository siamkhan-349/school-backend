from rest_framework.throttling import AnonRateThrottle


class LoginRateThrottle(AnonRateThrottle):
    """Tighter throttle for the public login endpoint."""

    scope = "login"


class OTPRateThrottle(AnonRateThrottle):
    """Separate ceiling for the forgot-password request/confirm pair.

    It must not share the login scope: five sign-ins plus one forgot request
    would lock a parent out of resetting their own password, while the OTP
    confirm is already bounded by the per-code attempt counter.
    """

    scope = "otp"