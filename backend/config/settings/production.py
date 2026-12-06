"""
Production settings — extends base.py.

Set DJANGO_SETTINGS_MODULE=config.settings.production and supply all required
environment variables via the deployment platform's secret manager or .env file
(never commit the actual .env to version control).
"""

import os

from .base import *  # noqa: F401, F403

DEBUG = False  # noqa: F405

# Keep database connections alive between requests unless the platform
# explicitly overrides DB_CONN_MAX_AGE. Gunicorn gthread reuses these across
# its worker threads, cutting per-request connection setup latency.
if "DB_CONN_MAX_AGE" not in os.environ:
    DB_CONN_MAX_AGE = 120  # noqa: F405
    for _db_config in DATABASES.values():  # noqa: F405
        _db_config["CONN_MAX_AGE"] = DB_CONN_MAX_AGE

SECRET_KEY = os.environ["SECRET_KEY"]

# Production security headers.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_BROWSER_XSS_FILTER = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"

# Session and CSRF cookies must be sent over HTTPS only in production.
SESSION_COOKIE_SECURE = True  # noqa: F405
CSRF_COOKIE_SECURE = True     # noqa: F405

# HSTS — enable once HTTPS is confirmed.
# SECURE_HSTS_SECONDS = 31536000
# SECURE_HSTS_INCLUDE_SUBDOMAINS = True
# SECURE_HSTS_PRELOAD = True

# Restrict CORS & CSRF strictly to explicit origins in production (no wildcard
# *.netlify.app / *.onrender.com / *.vercel.app regexes).
_prod_cors_env = os.environ.get("CORS_ALLOWED_ORIGINS", "")
_prod_csrf_env = os.environ.get("CSRF_TRUSTED_ORIGINS", "")

CORS_ALLOWED_ORIGIN_REGEXES = []
CORS_ALLOWED_ORIGINS = [
    o.strip()
    for o in [
        "https://anifatraderserp.netlify.app",
        "https://inventry-invoice.onrender.com",
        *([x for x in _prod_cors_env.split(",") if x.strip()]),
    ]
    if o.strip()
]
CSRF_TRUSTED_ORIGINS = [
    o.strip()
    for o in [
        "https://anifatraderserp.netlify.app",
        "https://inventry-invoice.onrender.com",
        *([x for x in _prod_csrf_env.split(",") if x.strip()]),
        *([x for x in _prod_cors_env.split(",") if x.strip()]),
    ]
    if o.strip()
]

# Behind Render's TLS reverse proxy, trust 1 proxy hop for client IP detection.
REST_FRAMEWORK = {  # noqa: F405
    **REST_FRAMEWORK,  # noqa: F405
    "NUM_PROXIES": int(os.environ.get("NUM_PROXIES", "1")),
}

# Require Admin authentication for OpenAPI schema & Swagger UI in production.
SPECTACULAR_SETTINGS = {  # noqa: F405
    **SPECTACULAR_SETTINGS,  # noqa: F405
    "SERVE_PUBLIC": False,
    "SERVE_PERMISSIONS": ["apps.common.permissions.IsAdmin"],
}
