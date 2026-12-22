import os
from pathlib import Path
import dj_database_url
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent
ENVIRONMENT = os.getenv("MORITON_ENVIRONMENT", "local").lower()
# Phase 1 deliberately has no external calendar sync. Legacy sync flags are
# ignored by the Phase 1 scheduler.
APPOINTMENT_DAILY_WORKLOAD_LIMIT_MINUTES = int(os.getenv("APPOINTMENT_DAILY_WORKLOAD_LIMIT_MINUTES", "480"))
APPOINTMENT_FIELD_TRAVEL_BUFFER_MINUTES = int(os.getenv("APPOINTMENT_FIELD_TRAVEL_BUFFER_MINUTES", "60"))
IS_DEPLOYED_ENVIRONMENT = ENVIRONMENT in {"dev", "development", "test", "uat", "nonproduction", "production"}
SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "unsafe-local-only" if not IS_DEPLOYED_ENVIRONMENT else "")
DEBUG = os.getenv("DJANGO_DEBUG", "0") == "1"
MORITON_COGNITO_ISSUER = os.getenv("MORITON_COGNITO_ISSUER", "").rstrip("/")
MORITON_COGNITO_APP_CLIENT_ID = os.getenv("MORITON_COGNITO_APP_CLIENT_ID", "")
ALLOWED_HOSTS = [host.strip() for host in os.getenv(
    "DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,clinical"
).split(",") if host.strip()]
if IS_DEPLOYED_ENVIRONMENT:
    if not SECRET_KEY or SECRET_KEY == "unsafe-local-only":
        raise ImproperlyConfigured("DJANGO_SECRET_KEY must be provided from the approved secret store")
    if DEBUG:
        raise ImproperlyConfigured("DJANGO_DEBUG must be disabled in deployed environments")
    if not ALLOWED_HOSTS or "*" in ALLOWED_HOSTS:
        raise ImproperlyConfigured("DJANGO_ALLOWED_HOSTS must contain explicit hostnames in deployed environments")
    if not os.getenv("DATABASE_URL"):
        raise ImproperlyConfigured("DATABASE_URL must be provided in deployed environments")
    if os.getenv("MORITON_LOCAL_AUTH_ENABLED", "0") == "1":
        raise ImproperlyConfigured("Local mock authentication cannot be enabled in deployed environments")
    if os.getenv("LOCAL_CALL24_BRIDGE_ENABLED", "0") == "1":
        raise ImproperlyConfigured("The local Call24 bridge cannot be enabled in deployed environments")
    if not MORITON_COGNITO_ISSUER.startswith("https://cognito-idp.") or not MORITON_COGNITO_APP_CLIENT_ID:
        raise ImproperlyConfigured("MORITON_COGNITO_ISSUER and MORITON_COGNITO_APP_CLIENT_ID are required in deployed environments")
ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
INSTALLED_APPS = ["django.contrib.contenttypes", "django.contrib.auth", "django.contrib.sessions", "rest_framework", "registry"]
MIDDLEWARE = [
    # ALB health probes use the target's private IP in Host. Handle only the
    # dedicated probe paths before Django's normal Host validation; ordinary
    # requests still pass through the complete middleware stack below.
    "registry.alb_healthcheck.AlbHealthCheckMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "registry.dev_cors.LocalFrontendCorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "registry.identity.ScopeMiddleware",
]
DATABASES = {"default": dj_database_url.parse(os.getenv(
    "DATABASE_URL",
    "postgresql://clinical:clinical@localhost:5432/clinical_db" if not IS_DEPLOYED_ENVIRONMENT else "",
), conn_max_age=60, conn_health_checks=True)}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True
TIME_ZONE = "UTC"
REST_FRAMEWORK = {
    "DEFAULT_PERMISSION_CLASSES": ["registry.identity.HasMoritonScope"],
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "registry.identity.CognitoBearerAuthentication",
        "registry.identity.MoritonSessionAuthentication",
    ],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "EXCEPTION_HANDLER": "registry.errors.moriton_exception_handler",
}
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SECURE = not DEBUG
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = 3600
APPOINTMENT_NO_SHOW_GRACE_MINUTES = int(os.getenv("APPOINTMENT_NO_SHOW_GRACE_MINUTES", "15"))
APPOINTMENT_NO_SHOW_FOLLOW_UP_HOURS = int(os.getenv("APPOINTMENT_NO_SHOW_FOLLOW_UP_HOURS", "24"))
INPATIENT_ASSESSMENT_DEADLINE = os.getenv("INPATIENT_ASSESSMENT_DEADLINE", "18:00")
INPATIENT_PRIORITY_LIST_TIME = os.getenv("INPATIENT_PRIORITY_LIST_TIME", "18:30")
INPATIENT_REQUIRED_QUALIFICATION_CODES = os.getenv("INPATIENT_REQUIRED_QUALIFICATION_CODES", "")
MORITON_LOCAL_AUTH_ENABLED = os.getenv("MORITON_LOCAL_AUTH_ENABLED", "0") == "1"
MORITON_FRONTEND_ORIGIN = os.getenv("MORITON_FRONTEND_ORIGIN", "http://localhost:5500")
CSRF_TRUSTED_ORIGINS = [MORITON_FRONTEND_ORIGIN] if DEBUG and MORITON_LOCAL_AUTH_ENABLED else []
LOCAL_AUTH_ACTOR_ID = os.getenv("LOCAL_AUTH_ACTOR_ID", "")
LOCAL_AUTH_ORGANIZATION_ID = os.getenv("LOCAL_AUTH_ORGANIZATION_ID", "")
LOCAL_AUTH_BRANCH_ID = os.getenv("LOCAL_AUTH_BRANCH_ID", "")
LOCAL_AUTH_ROLE = os.getenv("LOCAL_AUTH_ROLE", "")
LOCAL_AUTH_PERMISSIONS = os.getenv("LOCAL_AUTH_PERMISSIONS", "")
LOCAL_CALL24_BRIDGE_ENABLED = os.getenv("LOCAL_CALL24_BRIDGE_ENABLED", "0") == "1"
LOCAL_CALL24_BRIDGE_TOKEN = os.getenv("LOCAL_CALL24_BRIDGE_TOKEN", "")
