from django.test import TestCase

from core.permissions import ModuleGatePermission


class ModuleGateUnauthenticatedTests(TestCase):
    """Why the scanning endpoints need their own permission class.

    The shared gate lets an anonymous request through and relies on
    IsAuthenticated to stop it. Scanning has no IsAuthenticated, so reusing that
    gate would let a locked module's endpoints answer anyone.
    """

    def test_the_shared_gate_allows_an_anonymous_request(self):
        request = type("R", (), {"user": None, "path": "/scanning/status"})()
        self.assertTrue(ModuleGatePermission().has_permission(request, None))

