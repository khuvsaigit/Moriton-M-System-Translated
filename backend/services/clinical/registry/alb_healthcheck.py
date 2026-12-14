"""Handle ALB target health probes before Django validates the Host header.

Application Load Balancers send the target's private IP and health-check port
as the Host header. Those ephemeral task IPs should not be added to
ALLOWED_HOSTS. This middleware responds only to the two explicit health paths
and the ALB health-check user agent; all other requests continue through the
normal middleware stack and retain Django's host validation.
"""

from django.db import connection
from django.http import JsonResponse


class AlbHealthCheckMiddleware:
    """Return minimal liveness/readiness responses for ALB probes."""

    LIVE_PATH = "/api/v1/health/live"
    READY_PATH = "/api/v1/health/ready"
    USER_AGENT = "ELB-HealthChecker/2.0"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if (
            request.method == "GET"
            and request.headers.get("User-Agent") == self.USER_AGENT
        ):
            if request.path_info == self.LIVE_PATH:
                return self._response("ok", 200)
            if request.path_info == self.READY_PATH:
                try:
                    connection.ensure_connection()
                except Exception:
                    return self._response("not_ready", 503)
                return self._response("ready", 200)

        return self.get_response(request)

    @staticmethod
    def _response(status, status_code):
        response = JsonResponse({"status": status, "service": "clinical"}, status=status_code)
        response["Cache-Control"] = "no-store"
        return response
