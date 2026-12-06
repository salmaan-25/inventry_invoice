"""
Base settings for the Billing & Inventory Management System V1.

All shared settings live here. Environment-specific files (development.py,
production.py) import from this module and override only what they need.
"""

import os
from pathlib import Path
from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

# backend/ directory
BASE_DIR = Path(__file__).resolve().parent.parent.parent

# Load .env from the backend root (ignored in production when env vars are
# injected by the deployment platform).
load_dotenv(BASE_DIR / ".env")

# ---------------------------------------------------------------------------
# Core Django
# ---------------------------------------------------------------------------

SECRET_KEY = os.environ.get("SECRET_KEY", "django-insecure-dev-key-billing-inventory-v1")

DEBUG = os.environ.get("DEBUG", "False").lower() in ("1", "true", "yes")

ALLOWED_HOSTS = [
    h.strip()
    for h in os.environ.get("ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
    if h.strip()
]

# ---------------------------------------------------------------------------
# Application registry
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Cloudinary (Persistent media storage across container redeployments/restarts)
# ---------------------------------------------------------------------------

CLOUDINARY_CLOUD_NAME = os.environ.get("CLOUDINARY_CLOUD_NAME")
CLOUDINARY_API_KEY = os.environ.get("CLOUDINARY_API_KEY")
CLOUDINARY_API_SECRET = os.environ.get("CLOUDINARY_API_SECRET")

USE_CLOUDINARY = bool(
    CLOUDINARY_CLOUD_NAME and CLOUDINARY_API_KEY and CLOUDINARY_API_SECRET
)

if USE_CLOUDINARY:
    try:
        import cloudinary_storage  # noqa: F401
    except ImportError:
        USE_CLOUDINARY = False

DJANGO_APPS = [
    *(["cloudinary_storage"] if USE_CLOUDINARY else []),
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    *(["cloudinary"] if USE_CLOUDINARY else []),
]

THIRD_PARTY_APPS = [
    "rest_framework",
    "corsheaders",
    "drf_spectacular",
]

LOCAL_APPS = [
    "apps.common",
    "apps.accounts",
    "apps.company",
    "apps.customers",
    "apps.products",
    "apps.inventory",
    "apps.invoices",
    "apps.payments",
    "apps.delivery",
    "apps.expenses",
    "apps.other_income",
    "apps.dashboard",
]

INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS

# ---------------------------------------------------------------------------
# Custom user model — MUST be set before the first migration
# ---------------------------------------------------------------------------

AUTH_USER_MODEL = "accounts.User"

# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------

try:
    import whitenoise  # noqa: F401
    HAS_WHITENOISE = True
except ImportError:
    HAS_WHITENOISE = False

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",        # must be first
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.gzip.GZipMiddleware",
    *(["whitenoise.middleware.WhiteNoiseMiddleware"] if HAS_WHITENOISE else []),
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

# ---------------------------------------------------------------------------
# URLs and WSGI/ASGI
# ---------------------------------------------------------------------------

ROOT_URLCONF = "config.urls"

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

# ---------------------------------------------------------------------------
# Templates (needed only for the Django admin)
# ---------------------------------------------------------------------------

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

# ---------------------------------------------------------------------------
# Database — PostgreSQL (Supports both individual DB_* vars and DATABASE_URL)
# ---------------------------------------------------------------------------

import re
from urllib.parse import unquote, urlparse

if os.environ.get("DATABASE_URL"):
    raw_url = os.environ["DATABASE_URL"].strip()
    # Match standard or pooler postgres URI: postgresql://user:pass@host:port/dbname
    match = re.match(
        r"^(?:postgres|postgresql)://(?P<user>[^:]+):(?P<password>.+)@(?P<host>[^:/]+)(?::(?P<port>\d+))?/(?P<dbname>[^?#\s]+)",
        raw_url,
    )
    if match:
        data = match.groupdict()
        DATABASES = {
            "default": {
                "ENGINE": "django.db.backends.postgresql",
                "NAME": data["dbname"],
                "USER": unquote(data["user"]),
                "PASSWORD": unquote(data["password"]),
                "HOST": data["host"],
                "PORT": str(data["port"] or 5432),
                "OPTIONS": {
                    "connect_timeout": 15,
                },
            }
        }
    else:
        _db_url = urlparse(raw_url)
        DATABASES = {
            "default": {
                "ENGINE": "django.db.backends.postgresql",
                "NAME": _db_url.path.lstrip("/"),
                "USER": unquote(_db_url.username or "postgres"),
                "PASSWORD": unquote(_db_url.password or ""),
                "HOST": _db_url.hostname or "localhost",
                "PORT": str(_db_url.port or 5432),
                "OPTIONS": {
                    "connect_timeout": 15,
                },
            }
        }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ.get("DB_NAME", "billing_inventory"),
            "USER": os.environ.get("DB_USER", "postgres"),
            "PASSWORD": os.environ.get("DB_PASSWORD", ""),
            "HOST": os.environ.get("DB_HOST", "localhost"),
            "PORT": os.environ.get("DB_PORT", "5432"),
            "OPTIONS": {
                "connect_timeout": 15,
            },
        }
    }

# Persistent database connections. Local development and CI default to 0
# (close after each request) so test teardown is unaffected. Production
# overrides the default to a short-lived persistent pool (see production.py).
DB_CONN_MAX_AGE = int(os.environ.get("DB_CONN_MAX_AGE", "0"))
for _db_config in DATABASES.values():
    _db_config["CONN_MAX_AGE"] = DB_CONN_MAX_AGE
    _db_config["CONN_HEALTH_CHECKS"] = True

# ---------------------------------------------------------------------------
# Cache & sessions (Redis in production, in-process fallback everywhere else)
# ---------------------------------------------------------------------------

REDIS_URL = os.environ.get("REDIS_URL", "").strip()

# Cache invalidation normally waits for transaction.on_commit() so readers can
# never cache uncommitted financial/stock data. Development tests wrap every
# test in an open transaction, so they set this to True to exercise the real
# invalidation paths immediately.
CACHE_INVALIDATE_IMMEDIATE = False

if REDIS_URL:
    CACHES = {
        "default": {
            "BACKEND": "django_redis.cache.RedisCache",
            "LOCATION": REDIS_URL,
            "OPTIONS": {
                "CLIENT_CLASS": "django_redis.client.DefaultClient",
                "SOCKET_CONNECT_TIMEOUT": 2,
                "SOCKET_TIMEOUT": 2,
                # Fail open: a Redis blip falls back to Postgres instead of
                # turning API requests into HTTP 500s.
                "IGNORE_EXCEPTIONS": True,
                "CONNECTION_POOL_KWARGS": {
                    "max_connections": 50,
                    "retry_on_timeout": True,
                },
            },
            "KEY_PREFIX": "anifa_erp",
            "TIMEOUT": 300,
        }
    }
else:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "anifa-erp-locmem",
        }
    }

# ---------------------------------------------------------------------------
# Localisation and timezone
# ---------------------------------------------------------------------------

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True

# ---------------------------------------------------------------------------
# Static and media files
# ---------------------------------------------------------------------------

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

if USE_CLOUDINARY:
    CLOUDINARY_STORAGE = {
        "CLOUD_NAME": CLOUDINARY_CLOUD_NAME,
        "API_KEY": CLOUDINARY_API_KEY,
        "API_SECRET": CLOUDINARY_API_SECRET,
    }
    STORAGES = {
        "default": {
            "BACKEND": "cloudinary_storage.storage.MediaCloudinaryStorage",
        },
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
        },
    }
elif HAS_WHITENOISE:
    STORAGES = {
        "default": {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
        },
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
        },
    }

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

# ---------------------------------------------------------------------------
# Default primary key field type
# ---------------------------------------------------------------------------

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ---------------------------------------------------------------------------
# Password validation
# ---------------------------------------------------------------------------

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# ---------------------------------------------------------------------------
# Session
# ---------------------------------------------------------------------------

# With Redis available, sessions are read from the cache and persisted to the
# database (cached_db). Locally/CI the plain database backend is used.
SESSION_ENGINE = (
    "django.contrib.sessions.backends.cached_db"
    if REDIS_URL
    else "django.contrib.sessions.backends.db"
)
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"

# ---------------------------------------------------------------------------
# CSRF (D1: session cookie + CSRF)
# ---------------------------------------------------------------------------

CSRF_COOKIE_HTTPONLY = False   # the frontend JS must read this cookie
CSRF_COOKIE_SAMESITE = "Lax"
_cors_env = os.environ.get("CORS_ALLOWED_ORIGINS", "")
_csrf_env = os.environ.get("CSRF_TRUSTED_ORIGINS", "")

CSRF_TRUSTED_ORIGINS = [
    o.strip()
    for o in [
        "http://localhost:3000",
        "http://localhost:5173",
        "https://*.netlify.app",
        "https://*.onrender.com",
        "https://*.vercel.app",
        "https://anifatraderserp.netlify.app",
        "https://inventry-invoice.onrender.com",
        *([x for x in _csrf_env.split(",") if x.strip()]),
        *([x for x in _cors_env.split(",") if x.strip()]),
    ]
    if o.strip()
]

# ---------------------------------------------------------------------------
# CORS (D1: frontend on a different origin in development)
# ---------------------------------------------------------------------------

CORS_ALLOWED_ORIGINS = [
    o.strip()
    for o in [
        "http://localhost:3000",
        "http://localhost:5173",
        "https://anifatraderserp.netlify.app",
        "https://inventry-invoice.onrender.com",
        *([x for x in _cors_env.split(",") if x.strip()]),
    ]
    if o.strip()
]
CORS_ALLOWED_ORIGIN_REGEXES = [
    r"^https://.*\.netlify\.app$",
    r"^https://.*\.onrender\.com$",
    r"^https://.*\.vercel\.app$",
]
CORS_ALLOW_CREDENTIALS = True  # required for session cookies

# ---------------------------------------------------------------------------
# Django REST Framework
# ---------------------------------------------------------------------------

REST_FRAMEWORK = {
    # Every endpoint requires a signed-in user unless explicitly overridden.
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    # Session + CSRF authentication (D1). BasicAuthentication is NOT included
    # so there is no HTTP-Basic back-door.
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.SessionAuthentication",
    ],
    # JSON only — no browsable API HTML renderer.
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
    ],
    # Page-number pagination (Section 3.7).
    "DEFAULT_PAGINATION_CLASS": "apps.common.pagination.StandardPagination",
    "PAGE_SIZE": 20,
    # Uniform error shape (Section 3.6).
    "EXCEPTION_HANDLER": "apps.common.exceptions.custom_exception_handler",
    # Throttle rates
    "DEFAULT_THROTTLE_CLASSES": [],
    "DEFAULT_THROTTLE_RATES": {
        "login": "30/min",
    },
    # OpenAPI schema class.
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
}

# ---------------------------------------------------------------------------
# Login freeze & security alert configuration
# ---------------------------------------------------------------------------

LOGIN_MAX_FAILED_ATTEMPTS = int(os.environ.get("LOGIN_MAX_FAILED_ATTEMPTS", "5"))
LOGIN_FREEZE_SECONDS = int(os.environ.get("LOGIN_FREEZE_SECONDS", "300"))
LOGIN_FAILURE_WINDOW_SECONDS = int(
    os.environ.get("LOGIN_FAILURE_WINDOW_SECONDS", "600")
)
LOGIN_GLOBAL_FREEZE_ON_LOCKOUT = (
    os.environ.get("LOGIN_GLOBAL_FREEZE_ON_LOCKOUT", "True").lower()
    in ("1", "true", "yes")
)

SECURITY_ALERT_EMAIL = os.environ.get(
    "SECURITY_ALERT_EMAIL", "mohamed.salmaan2004@gmail.com"
).strip()
SECURITY_ALERT_FROM_EMAIL = os.environ.get("SECURITY_ALERT_FROM_EMAIL", "").strip()
BREVO_API_KEY = os.environ.get("BREVO_API_KEY", "").strip()
RESEND_API_KEY = os.environ.get("RESEND_API_KEY", "").strip()

EMAIL_HOST = os.environ.get("EMAIL_HOST", "").strip()
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587"))
EMAIL_USE_TLS = os.environ.get("EMAIL_USE_TLS", "True").lower() in ("1", "true", "yes")
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "").strip()
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "").strip()
DEFAULT_FROM_EMAIL = os.environ.get(
    "DEFAULT_FROM_EMAIL",
    SECURITY_ALERT_FROM_EMAIL or "noreply@anifatraders.local",
)

# ---------------------------------------------------------------------------
# drf-spectacular (OpenAPI)
# ---------------------------------------------------------------------------

SPECTACULAR_SETTINGS = {
    "TITLE": "Billing & Inventory Management System API",
    "DESCRIPTION": (
        "V1 backend API for the Billing & Inventory Management System. "
        "Authentication: session cookie + CSRF (D1). "
        "Money and quantity fields are returned as strings."
    ),
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    # Enums as strings, not integers.
    "ENUM_GENERATE_CHOICE_DESCRIPTION": False,
}

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "{levelname} {asctime} {module} {process:d} {thread:d} {message}",
            "style": "{",
        },
        "simple": {
            "format": "{levelname} {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "simple",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "WARNING",
    },
    "loggers": {
        "django": {
            "handlers": ["console"],
            "level": os.environ.get("DJANGO_LOG_LEVEL", "INFO"),
            "propagate": False,
        },
        "apps": {
            "handlers": ["console"],
            "level": "DEBUG",
            "propagate": False,
        },
    },
}
