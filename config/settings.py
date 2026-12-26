"""
Django settings for the Dream Colors backend.

Every environment-specific value comes from an environment variable (or a
local, git-ignored `.env` file). See `.env.example` for development and
`.env.production.example` for production. Real environment variables always
win over `.env`.
"""

import os
import sys
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

# A local .env file is for development. ENV_FILE="" disables loading it
# (the settings tests use this to start from a clean environment).
_env_file = os.environ.get("ENV_FILE", str(BASE_DIR / ".env"))

if _env_file:
    try:
        load_dotenv(_env_file)
    except UnicodeDecodeError:
        raise ImproperlyConfigured(
            f"{_env_file} is not saved as UTF-8 (Windows PowerShell's '>' "
            "writes UTF-16). Re-create it with Set-Content -Encoding ascii, "
            "or save it as UTF-8 in your editor."
        )


# ----------------------------------------------------------------------
# environment helpers
# ----------------------------------------------------------------------

def _env(name, default=None):
    """Environment variable; an empty value counts as unset."""
    value = os.environ.get(name)

    if value is None or value.strip() == "":
        return default

    return value.strip()


def _bool(name, default=False):
    value = _env(name)

    if value is None:
        return default

    if value.lower() in ("1", "true", "yes", "on"):
        return True

    if value.lower() in ("0", "false", "no", "off"):
        return False

    raise ImproperlyConfigured(f"{name} must be true or false, not {value!r}.")


def _int(name, default=None):
    value = _env(name)

    if value is None:
        return default

    try:
        return int(value)
    except ValueError:
        raise ImproperlyConfigured(f"{name} must be a whole number, not {value!r}.")


def _list(name, default=()):
    value = _env(name)

    if value is None:
        return list(default)

    return [item.strip() for item in value.split(",") if item.strip()]


def _required(name):
    value = _env(name)

    if value is None:
        raise ImproperlyConfigured(
            f"Missing required environment variable {name}. "
            "Copy .env.example to .env and fill it in (see README)."
        )

    return value


# True when running `manage.py test`.
TESTING = len(sys.argv) > 1 and sys.argv[1] == "test"


# ----------------------------------------------------------------------
# core
# ----------------------------------------------------------------------

DEBUG = _bool("DEBUG", False)

# The key that used to be committed in this file. It is in the git history,
# so it must never be used outside local development.
_LEAKED_SECRET_KEYS = {
    "django-insecure-a4o(&c9exsx@dvbz@og#qm%5$lnl7^tg^xa463veup-dh$u_^o",
}

SECRET_KEY = _env("SECRET_KEY")

if SECRET_KEY is None:
    if not DEBUG:
        raise ImproperlyConfigured(
            "SECRET_KEY is required when DEBUG is off. Generate one with: "
            'python -c "from django.core.management.utils import '
            'get_random_secret_key as g; print(g())"'
        )

    SECRET_KEY = "django-insecure-development-only-key-not-for-production"
elif SECRET_KEY in _LEAKED_SECRET_KEYS and not DEBUG:
    raise ImproperlyConfigured(
        "This SECRET_KEY was committed to the repository and is compromised. "
        "Generate a new one."
    )

ALLOWED_HOSTS = _list("ALLOWED_HOSTS")

if not ALLOWED_HOSTS:
    if DEBUG:
        ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]"]
    elif not TESTING:
        raise ImproperlyConfigured(
            "ALLOWED_HOSTS is required when DEBUG is off "
            "(comma-separated hostnames)."
        )


# ----------------------------------------------------------------------
# application definition
# ----------------------------------------------------------------------

INSTALLED_APPS = [
    'payments',
    'cart',
    'orders',
    'analytics',
    'django_filters',
    'corsheaders',
    'products',
    'rest_framework.authtoken',
    'users',
    'api',
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
]

MIDDLEWARE = [
    # CORS must come before anything that can generate a response.
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'


# ----------------------------------------------------------------------
# database
# ----------------------------------------------------------------------

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': _env('DB_NAME', 'django-db'),
        'USER': _env('DB_USER', 'postgres'),
        'PASSWORD': _required('DB_PASSWORD'),
        'HOST': _env('DB_HOST', 'localhost'),
        'PORT': _env('DB_PORT', '5432'),
        # Reuse connections between requests (and verify them before use).
        'CONN_MAX_AGE': 0 if TESTING else _int('DB_CONN_MAX_AGE', 60),
        'CONN_HEALTH_CHECKS': True,
    }
}

if _env('DB_SSLMODE'):
    DATABASES['default']['OPTIONS'] = {'sslmode': _env('DB_SSLMODE')}


# ----------------------------------------------------------------------
# passwords and authentication
# ----------------------------------------------------------------------

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

if TESTING:
    # Hashing is deliberately slow; tests create thousands of users.
    PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']

AUTH_USER_MODEL = 'users.User'

# Password-reset links are single-use and expire after this many minutes.
PASSWORD_RESET_TIMEOUT = _int('PASSWORD_RESET_TIMEOUT_MINUTES', 60) * 60

# Page in the React app that receives ?uid=...&token=... from the email link.
PASSWORD_RESET_FRONTEND_URL = _env('PASSWORD_RESET_FRONTEND_URL', 'http://localhost:5173/reset-password')

# Idempotency-Key: how long a finished request is remembered, and how long a
# request counts as "still running" before a retry may take it over.
IDEMPOTENCY_TTL_HOURS = _int('IDEMPOTENCY_TTL_HOURS', 24)
IDEMPOTENCY_LOCK_SECONDS = _int('IDEMPOTENCY_LOCK_SECONDS', 120)

# API tokens stop working this many days after they were issued.
AUTH_TOKEN_TTL_DAYS = _int('AUTH_TOKEN_TTL_DAYS', 14)


# ----------------------------------------------------------------------
# internationalisation
# ----------------------------------------------------------------------

LANGUAGE_CODE = 'en-us'

TIME_ZONE = 'UTC'

USE_I18N = True

USE_TZ = True


# ----------------------------------------------------------------------
# static and media files
# ----------------------------------------------------------------------

STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'

MEDIA_URL = '/media/'
MEDIA_ROOT = Path(_env('MEDIA_ROOT', str(BASE_DIR / 'media')))


# ----------------------------------------------------------------------
# HTTPS and browser security
# ----------------------------------------------------------------------
# Secure by default whenever DEBUG is off. If TLS is terminated by a reverse
# proxy, set USE_X_FORWARDED_PROTO=true so Django knows the request was HTTPS.

SECURE_SSL_REDIRECT = _bool('SECURE_SSL_REDIRECT', not DEBUG and not TESTING)
SECURE_REDIRECT_EXEMPT = [r'^health/']          # plain-HTTP health checks

SESSION_COOKIE_SECURE = _bool('SECURE_COOKIES', not DEBUG)
CSRF_COOKIE_SECURE = SESSION_COOKIE_SECURE
SESSION_COOKIE_HTTPONLY = True

# Turn on only after HTTPS is verified (browsers remember it): 31536000 = 1 year.
SECURE_HSTS_SECONDS = _int('SECURE_HSTS_SECONDS', 0)
SECURE_HSTS_INCLUDE_SUBDOMAINS = _bool('SECURE_HSTS_INCLUDE_SUBDOMAINS', False)
SECURE_HSTS_PRELOAD = _bool('SECURE_HSTS_PRELOAD', False)

if _bool('USE_X_FORWARDED_PROTO', False):
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = 'same-origin'
X_FRAME_OPTIONS = 'DENY'

CSRF_TRUSTED_ORIGINS = _list('CSRF_TRUSTED_ORIGINS')


# ----------------------------------------------------------------------
# CORS (the React front end runs on a different origin)
# ----------------------------------------------------------------------

CORS_ALLOWED_ORIGINS = _list(
    'CORS_ALLOWED_ORIGINS',
    default=[
        'http://localhost:3000', 'http://127.0.0.1:3000',
        'http://localhost:5173', 'http://127.0.0.1:5173',
    ] if DEBUG else [],
)
CORS_ALLOW_ALL_ORIGINS = False
# Browsers only send (and let JavaScript read) headers the server names here.
from corsheaders.defaults import default_headers  # noqa: E402

CORS_ALLOW_HEADERS = (*default_headers, 'idempotency-key')
CORS_EXPOSE_HEADERS = ['Idempotent-Replayed', 'Retry-After']
CORS_ALLOW_CREDENTIALS = False      # token header auth, no cookies


# ----------------------------------------------------------------------
# cache (used by API throttling)
# ----------------------------------------------------------------------
# With several worker processes use Redis so throttle counters are shared:
#   uv add redis   and set REDIS_URL=redis://host:6379/1

# Tests never touch the production Redis: they use TEST_REDIS_URL (or the
# in-memory cache) because some tests clear the whole cache.
_REDIS_URL = _env('TEST_REDIS_URL') if TESTING else _env('REDIS_URL')

if _REDIS_URL:
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.redis.RedisCache',
            'LOCATION': _REDIS_URL,
            'KEY_PREFIX': 'dreamcolors',
            'OPTIONS': {
                # Never let a slow or dead Redis hang a request.
                'socket_connect_timeout': 1,
                'socket_timeout': 1,
                'health_check_interval': 30,
            },
        }
    }
else:
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        }
    }


# ----------------------------------------------------------------------
# REST framework
# ----------------------------------------------------------------------

_THROTTLE_RATES = {
    'anon': _env('THROTTLE_ANON', '120/min'),
    'user': _env('THROTTLE_USER', '600/min'),
    'login': _env('THROTTLE_LOGIN', '10/min'),           # per IP address
    'login_user': _env('THROTTLE_LOGIN_USER', '5/min'),  # per submitted username
    'login_hour': _env('THROTTLE_LOGIN_HOUR', '60/hour'),            # per IP address
    'login_user_hour': _env('THROTTLE_LOGIN_USER_HOUR', '20/hour'),  # per submitted username
    'register': _env('THROTTLE_REGISTER', '10/hour'),    # per IP address
    'payment_initiate': _env('THROTTLE_PAYMENT_INITIATE', '10/hour'),   # per user
    'payment_callback': _env('THROTTLE_PAYMENT_CALLBACK', '120/min'),   # per IP address
    'checkout': _env('THROTTLE_CHECKOUT', '10/min'),                    # per user
    'image_upload': _env('THROTTLE_IMAGE_UPLOAD', '30/min'),            # per user
    'password_change': _env('THROTTLE_PASSWORD_CHANGE', '5/hour'),          # per user
    'password_forgot_ip': _env('THROTTLE_PASSWORD_FORGOT_IP', '5/hour'),    # per IP address
    'password_forgot_email': _env('THROTTLE_PASSWORD_FORGOT_EMAIL', '3/hour'),  # per email address
    'password_reset': _env('THROTTLE_PASSWORD_RESET', '10/hour'),           # per IP address
}

if TESTING:
    _THROTTLE_RATES = {scope: '1000000/min' for scope in _THROTTLE_RATES}

_RENDERERS = ['rest_framework.renderers.JSONRenderer']

if DEBUG:
    _RENDERERS.append('rest_framework.renderers.BrowsableAPIRenderer')

REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'users.authentication.ExpiringTokenAuthentication',
    ],
    # Secure by default: a view that forgets permission_classes is private.
    # Public endpoints must say AllowAny explicitly.
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    'DEFAULT_THROTTLE_CLASSES': [
        'config.throttling.AnonThrottle',
        'config.throttling.UserThrottle',
    ],
    'DEFAULT_THROTTLE_RATES': _THROTTLE_RATES,
    'DEFAULT_RENDERER_CLASSES': _RENDERERS,
    # Number of reverse proxies in front of Django (for client IP detection).
    'NUM_PROXIES': _int('NUM_PROXIES', None),
}

# ----------------------------------------------------------------------
# online payments (SSLCommerz)
# ----------------------------------------------------------------------
# Off until you enable it AND provide credentials. Sandbox mode is the
# default; a system check warns if production still uses it.

PAYMENTS_ENABLED = _bool('PAYMENTS_ENABLED', False)
SSLCOMMERZ_STORE_ID = _env('SSLCOMMERZ_STORE_ID', '')
SSLCOMMERZ_STORE_PASSWORD = _env('SSLCOMMERZ_STORE_PASSWORD', '')
SSLCOMMERZ_SANDBOX = _bool('SSLCOMMERZ_SANDBOX', True)
SSLCOMMERZ_TIMEOUT_SECONDS = _int('SSLCOMMERZ_TIMEOUT_SECONDS', 20)

# The test runner forces DEBUG off, which would make the production-only
# payment warnings fire on every test run. They stay active everywhere else.
if TESTING:
    SILENCED_SYSTEM_CHECKS = ['payments.W001', 'payments.W002']
# Public URL of THIS backend, reachable by the gateway (callbacks) and the
# customer's browser. Must be https in production.
PAYMENT_PUBLIC_BASE_URL = _env('PAYMENT_PUBLIC_BASE_URL', 'http://localhost:8000').rstrip('/')

# Where the customer's browser is sent after paying (the React app).
PAYMENT_FRONTEND_RESULT_URL = _env('PAYMENT_FRONTEND_RESULT_URL', 'http://localhost:5173/payment/result')

# A payment attempt still unpaid after this long is marked expired.
PAYMENT_ATTEMPT_EXPIRY_MINUTES = _int('PAYMENT_ATTEMPT_EXPIRY_MINUTES', 60)

# SSLCommerz requires a postcode; we do not collect one.
PAYMENT_CUSTOMER_POSTCODE = _env('PAYMENT_CUSTOMER_POSTCODE', '1000')

# ----------------------------------------------------------------------
# email
# ----------------------------------------------------------------------

EMAIL_BACKEND = _env(
    'EMAIL_BACKEND', 'django.core.mail.backends.console.EmailBackend'
)
EMAIL_HOST = _env('EMAIL_HOST', 'localhost')
EMAIL_PORT = _int('EMAIL_PORT', 25)
EMAIL_HOST_USER = _env('EMAIL_HOST_USER', '')
EMAIL_HOST_PASSWORD = _env('EMAIL_HOST_PASSWORD', '')
EMAIL_USE_TLS = _bool('EMAIL_USE_TLS', False)
DEFAULT_FROM_EMAIL = _env('DEFAULT_FROM_EMAIL', 'Dream Colors <no-reply@localhost>')
SERVER_EMAIL = DEFAULT_FROM_EMAIL


# ----------------------------------------------------------------------
# logging (console; the platform collects stdout)
# ----------------------------------------------------------------------

LOG_LEVEL = _env('LOG_LEVEL', 'CRITICAL' if TESTING else 'INFO').upper()

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'standard': {
            'format': '%(asctime)s %(levelname)s %(name)s %(message)s',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'standard',
        },
    },
    'root': {
        'handlers': ['console'],
        'level': LOG_LEVEL,
    },
    'loggers': {
        # unhandled errors (HTTP 500) with tracebacks
        'django.request': {'level': 'CRITICAL' if TESTING else 'ERROR'},
        # CSRF failures, suspicious requests, disallowed hosts
        'django.security': {'level': 'CRITICAL' if TESTING else 'WARNING'},
    },
}