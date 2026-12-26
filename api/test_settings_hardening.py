"""Settings are exercised in fresh Python processes with a clean environment,
so a developer's local .env (or the test environment) can't hide problems."""
import os
import subprocess
import sys
from pathlib import Path

from django.core.management.utils import get_random_secret_key
from django.test import SimpleTestCase

BASE_DIR = Path(__file__).resolve().parent.parent

CONTROLLED = (
    "SECRET_KEY", "DEBUG", "ALLOWED_HOSTS", "DB_PASSWORD", "DB_NAME", "DB_USER",
    "DB_HOST", "DB_PORT", "DB_SSLMODE", "DB_CONN_MAX_AGE", "SECURE_SSL_REDIRECT",
    "SECURE_COOKIES", "SECURE_HSTS_SECONDS", "SECURE_HSTS_INCLUDE_SUBDOMAINS",
    "SECURE_HSTS_PRELOAD", "USE_X_FORWARDED_PROTO", "CORS_ALLOWED_ORIGINS",
    "CSRF_TRUSTED_ORIGINS", "REDIS_URL", "NUM_PROXIES", "AUTH_TOKEN_TTL_DAYS",
    "THROTTLE_ANON", "THROTTLE_USER", "THROTTLE_LOGIN", "THROTTLE_LOGIN_USER",
    "THROTTLE_REGISTER", "THROTTLE_LOGIN_HOUR", "THROTTLE_LOGIN_USER_HOUR", "THROTTLE_CHECKOUT",
    "THROTTLE_IMAGE_UPLOAD", "REDIS_URL", "TEST_REDIS_URL", "IDEMPOTENCY_TTL_HOURS",
    "IDEMPOTENCY_LOCK_SECONDS", "LOG_LEVEL", "MEDIA_ROOT", "EMAIL_BACKEND", "EMAIL_HOST", "ENV_FILE",
    "PASSWORD_RESET_FRONTEND_URL", "PASSWORD_RESET_TIMEOUT_MINUTES", "PAYMENTS_ENABLED",
)

LEAKED_KEY = "django-insecure-a4o(&c9exsx@dvbz@og#qm%5$lnl7^tg^xa463veup-dh$u_^o"


def production_env(**overrides):
    env = {
        "DEBUG": "false",
        "SECRET_KEY": get_random_secret_key(),
        "ALLOWED_HOSTS": "shop.example.com",
        "DB_PASSWORD": "not-a-real-password",
        "SECURE_HSTS_SECONDS": "31536000",
        "SECURE_HSTS_INCLUDE_SUBDOMAINS": "true",
        "SECURE_HSTS_PRELOAD": "true",
        "USE_X_FORWARDED_PROTO": "true",
        "CORS_ALLOWED_ORIGINS": "https://shop.example.com",
        # Password-reset emails must really be sent, to links on https.
        "EMAIL_BACKEND": "django.core.mail.backends.smtp.EmailBackend",
        "EMAIL_HOST": "smtp.example.com",
        "PASSWORD_RESET_FRONTEND_URL": "https://shop.example.com/reset-password",
    }
    env.update(overrides)
    return {k: v for k, v in env.items() if v is not None}


def run(code, env):
    clean = {k: v for k, v in os.environ.items() if k not in CONTROLLED}
    clean.update(ENV_FILE="", DJANGO_SETTINGS_MODULE="config.settings", **env)

    return subprocess.run(
        [sys.executable, "-c", code], cwd=BASE_DIR, env=clean,
        capture_output=True, text=True, timeout=90,
    )


def value(expression, env):
    result = run(
        f"from django.conf import settings; print(repr({expression}))", env
    )
    assert result.returncode == 0, result.stderr
    return eval(result.stdout.strip())


class ProductionSettingsTests(SimpleTestCase):

    def test_idempotency_settings(self):
        self.assertEqual(value("settings.IDEMPOTENCY_TTL_HOURS", production_env()), 24)
        self.assertEqual(value("settings.IDEMPOTENCY_LOCK_SECONDS", production_env()), 120)
        env = production_env(IDEMPOTENCY_TTL_HOURS="6", IDEMPOTENCY_LOCK_SECONDS="30")
        self.assertEqual(value("settings.IDEMPOTENCY_TTL_HOURS", env), 6)
        self.assertEqual(value("settings.IDEMPOTENCY_LOCK_SECONDS", env), 30)

    def test_browsers_may_send_and_read_the_idempotency_headers(self):
        self.assertIn("idempotency-key", value("settings.CORS_ALLOW_HEADERS", production_env()))
        self.assertEqual(value("settings.CORS_EXPOSE_HEADERS", production_env()), ["Idempotent-Replayed", "Retry-After"])

    def test_a_production_configuration_passes_the_deploy_check(self):
        result = run(
            "import django; django.setup();"
            "from django.core.management import call_command;"
            "call_command('check', '--deploy', '--fail-level', 'WARNING')",
            production_env(),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("no issues", result.stdout + result.stderr)

    def test_debug_defaults_to_off(self):
        self.assertIs(value("settings.DEBUG", production_env(DEBUG=None)), False)

    def test_production_is_secure_by_default(self):
        env = production_env(
            SECURE_HSTS_SECONDS=None, SECURE_HSTS_INCLUDE_SUBDOMAINS=None,
            SECURE_HSTS_PRELOAD=None, USE_X_FORWARDED_PROTO=None,
        )
        self.assertIs(value("settings.SECURE_SSL_REDIRECT", env), True)
        self.assertIs(value("settings.SESSION_COOKIE_SECURE", env), True)
        self.assertIs(value("settings.CSRF_COOKIE_SECURE", env), True)
        self.assertEqual(value("settings.X_FRAME_OPTIONS", env), "DENY")
        self.assertEqual(value("settings.CORS_ALLOWED_ORIGINS", env.copy() | {"CORS_ALLOWED_ORIGINS": ""}), [])
        self.assertIs(value("settings.CORS_ALLOW_ALL_ORIGINS", env), False)

    def test_production_json_only_and_private_by_default(self):
        renderers = value("settings.REST_FRAMEWORK['DEFAULT_RENDERER_CLASSES']", production_env())
        self.assertEqual(renderers, ["rest_framework.renderers.JSONRenderer"])
        permissions = value("settings.REST_FRAMEWORK['DEFAULT_PERMISSION_CLASSES']", production_env())
        self.assertEqual(permissions, ["rest_framework.permissions.IsAuthenticated"])

    def test_real_throttle_rates_apply_outside_tests(self):
        rates = value("settings.REST_FRAMEWORK['DEFAULT_THROTTLE_RATES']", production_env())
        self.assertEqual(rates["login"], "10/min")
        self.assertEqual(rates["login_user"], "5/min")
        self.assertEqual(rates["register"], "10/hour")
        self.assertEqual(
            value("settings.REST_FRAMEWORK['DEFAULT_THROTTLE_RATES']['anon']",
                production_env(THROTTLE_ANON="30/min")), "30/min")

    def test_proxy_and_tls_settings_follow_the_environment(self):
        self.assertEqual(value("settings.SECURE_PROXY_SSL_HEADER", production_env()),
                        ("HTTP_X_FORWARDED_PROTO", "https"))
        self.assertIsNone(value("getattr(settings, 'SECURE_PROXY_SSL_HEADER', None)",
                                production_env(USE_X_FORWARDED_PROTO=None)))
        self.assertEqual(value("settings.REST_FRAMEWORK['NUM_PROXIES']", production_env(NUM_PROXIES="2")), 2)

    def test_database_settings_come_from_the_environment(self):
        db = value("settings.DATABASES['default']", production_env(
            DB_NAME="shop", DB_USER="app", DB_HOST="db.internal", DB_PORT="6543", DB_SSLMODE="require"))
        self.assertEqual((db["NAME"], db["USER"], db["HOST"], db["PORT"]), ("shop", "app", "db.internal", "6543"))
        self.assertEqual(db["PASSWORD"], "not-a-real-password")
        self.assertEqual(db["OPTIONS"], {"sslmode": "require"})
        self.assertEqual(db["CONN_MAX_AGE"], 60)

    def test_password_reset_settings(self):
        self.assertEqual(value("settings.PASSWORD_RESET_TIMEOUT", production_env()), 3600)
        self.assertEqual(value("settings.PASSWORD_RESET_TIMEOUT", production_env(PASSWORD_RESET_TIMEOUT_MINUTES="15")), 900)
        self.assertEqual(value("settings.PASSWORD_RESET_FRONTEND_URL", production_env()), "https://shop.example.com/reset-password")
        rates = value("settings.REST_FRAMEWORK['DEFAULT_THROTTLE_RATES']", production_env())
        self.assertEqual((rates["password_change"], rates["password_forgot_ip"], rates["password_forgot_email"], rates["password_reset"]),
                        ("5/hour", "5/hour", "3/hour", "10/hour"))

    def test_production_without_real_email_fails_the_deploy_check(self):
        result = run(
            "import django; django.setup();"
            "from django.core.management import call_command;"
            "call_command('check', '--deploy', '--fail-level', 'WARNING')",
            production_env(EMAIL_BACKEND=None),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("users.W002", result.stdout + result.stderr)
    def test_new_rate_limits_and_their_environment_overrides(self):
        rates = value("settings.REST_FRAMEWORK['DEFAULT_THROTTLE_RATES']", production_env())
        self.assertEqual((rates["login_hour"], rates["login_user_hour"], rates["checkout"], rates["image_upload"]),
                        ("60/hour", "20/hour", "10/min", "30/min"))
        self.assertEqual(
            value("settings.REST_FRAMEWORK['DEFAULT_THROTTLE_RATES']['checkout']", production_env(THROTTLE_CHECKOUT="3/min")),
            "3/min")
        self.assertEqual(value("settings.REST_FRAMEWORK['DEFAULT_THROTTLE_CLASSES']", production_env()),
                        ["config.throttling.AnonThrottle", "config.throttling.UserThrottle"])

    def test_the_cache_is_in_memory_without_redis(self):
        self.assertEqual(value("settings.CACHES['default']['BACKEND']", production_env()),
                        "django.core.cache.backends.locmem.LocMemCache")

    def test_redis_cache_configuration(self):
        config = value("settings.CACHES['default']", production_env(REDIS_URL="redis://cache.internal:6379/1"))
        self.assertEqual(config["BACKEND"], "django.core.cache.backends.redis.RedisCache")
        self.assertEqual(config["LOCATION"], "redis://cache.internal:6379/1")
        self.assertEqual(config["KEY_PREFIX"], "dreamcolors")
        # A dead Redis must fail fast, never hang a request.
        self.assertEqual((config["OPTIONS"]["socket_connect_timeout"], config["OPTIONS"]["socket_timeout"]), (1, 1))

    def test_test_runs_never_touch_the_production_redis(self):
        code = ("import sys; sys.argv = ['manage.py', 'test']; import django; django.setup();"
                "from django.conf import settings; c = settings.CACHES['default'];"
                "print(c['BACKEND'].rsplit('.', 1)[1], c.get('LOCATION'))")
        result = run(code, production_env(REDIS_URL="redis://prod-redis:6379/0"))
        self.assertEqual(result.stdout.split(), ["LocMemCache", "None"], result.stderr)
        result = run(code, production_env(REDIS_URL="redis://prod-redis:6379/0", TEST_REDIS_URL="redis://localhost:6379/9"))
        self.assertEqual(result.stdout.split(), ["RedisCache", "redis://localhost:6379/9"], result.stderr)
    def test_token_lifetime_is_configurable(self):
        self.assertEqual(value("settings.AUTH_TOKEN_TTL_DAYS", production_env()), 14)
        self.assertEqual(value("settings.AUTH_TOKEN_TTL_DAYS", production_env(AUTH_TOKEN_TTL_DAYS="3")), 3)


class MisconfigurationFailsFastTests(SimpleTestCase):

    def assertRejected(self, env, mentions):
        result = run("import django; django.setup()", env)
        self.assertNotEqual(result.returncode, 0, "settings accepted a bad configuration")
        self.assertIn("ImproperlyConfigured", result.stderr)
        self.assertIn(mentions, result.stderr)

    def test_missing_secret_key_in_production(self):
        self.assertRejected(production_env(SECRET_KEY=None), "SECRET_KEY")

    def test_the_leaked_secret_key_is_refused_in_production(self):
        self.assertRejected(production_env(SECRET_KEY=LEAKED_KEY), "compromised")

    def test_missing_database_password(self):
        self.assertRejected(production_env(DB_PASSWORD=None), "DB_PASSWORD")

    def test_missing_allowed_hosts_in_production(self):
        self.assertRejected(production_env(ALLOWED_HOSTS=None), "ALLOWED_HOSTS")

    def test_garbage_values_are_rejected_not_ignored(self):
        self.assertRejected(production_env(DEBUG="maybe"), "DEBUG")
        self.assertRejected(production_env(SECURE_HSTS_SECONDS="a year"), "SECURE_HSTS_SECONDS")
        self.assertRejected(production_env(NUM_PROXIES="two"), "NUM_PROXIES")


class DevelopmentSettingsTests(SimpleTestCase):

    def dev_env(self, **extra):
        env = {"DEBUG": "true", "DB_PASSWORD": "dev"}
        env.update(extra)
        return env

    def test_development_needs_only_the_database_password(self):
        result = run("import django; django.setup(); print('ok')", self.dev_env())
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_development_defaults(self):
        env = self.dev_env()
        self.assertEqual(value("settings.ALLOWED_HOSTS", env), ["localhost", "127.0.0.1", "[::1]"])
        self.assertIs(value("settings.SECURE_SSL_REDIRECT", env), False)
        self.assertIs(value("settings.SESSION_COOKIE_SECURE", env), False)
        self.assertIn("http://localhost:3000", value("settings.CORS_ALLOWED_ORIGINS", env))
        self.assertIn("rest_framework.renderers.BrowsableAPIRenderer",
                    value("settings.REST_FRAMEWORK['DEFAULT_RENDERER_CLASSES']", env))

    def test_the_leaked_key_is_tolerated_only_in_development(self):
        result = run("import django; django.setup(); print('ok')", self.dev_env(SECRET_KEY=LEAKED_KEY))
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_dotenv_file_is_loaded_and_real_environment_wins(self):
        env_file = BASE_DIR / ".env.settings-test"
        env_file.write_text("DEBUG=true\nDB_PASSWORD=from-file\nDB_NAME=from_file\n")
        try:
            env = {"ENV_FILE": str(env_file), "DB_NAME": "from_environment"}
            clean = {k: v for k, v in os.environ.items() if k not in CONTROLLED}
            clean.update(DJANGO_SETTINGS_MODULE="config.settings", **env)
            result = subprocess.run(
                [sys.executable, "-c",
                "from django.conf import settings as s; d = s.DATABASES['default']; print(d['PASSWORD'], d['NAME'])"],
                cwd=BASE_DIR, env=clean, capture_output=True, text=True, timeout=90)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.split(), ["from-file", "from_environment"])
        finally:
            env_file.unlink(missing_ok=True)

    def test_a_utf16_env_file_gives_a_clear_error(self):
        # Windows PowerShell 5.1 writes UTF-16 when you use ">" redirection.
        env_file = BASE_DIR / ".env.utf16-test"
        env_file.write_bytes("DEBUG=true\r\nDB_PASSWORD=pw\r\n".encode("utf-16"))
        try:
            clean = {k: v for k, v in os.environ.items() if k not in CONTROLLED}
            clean.update(DJANGO_SETTINGS_MODULE="config.settings", ENV_FILE=str(env_file))
            result = subprocess.run(
                [sys.executable, "-c", "import django; django.setup()"],
                cwd=BASE_DIR, env=clean, capture_output=True, text=True, timeout=90)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("ImproperlyConfigured", result.stderr)
            self.assertIn("UTF-8", result.stderr)
            self.assertNotIn("UnicodeDecodeError: 'utf-8'", result.stderr.split("ImproperlyConfigured")[-1])
        finally:
            env_file.unlink(missing_ok=True)

    def test_a_utf8_env_file_with_a_bom_still_loads(self):
        env_file = BASE_DIR / ".env.bom-test"
        env_file.write_bytes(b"\xef\xbb\xbfDEBUG=true\r\nDB_PASSWORD=from-bom-file\r\n")
        try:
            clean = {k: v for k, v in os.environ.items() if k not in CONTROLLED}
            clean.update(DJANGO_SETTINGS_MODULE="config.settings", ENV_FILE=str(env_file))
            result = subprocess.run(
                [sys.executable, "-c",
                "from django.conf import settings as s; print(s.DEBUG, s.DATABASES['default']['PASSWORD'])"],
                cwd=BASE_DIR, env=clean, capture_output=True, text=True, timeout=90)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.split(), ["True", "from-bom-file"])
        finally:
            env_file.unlink(missing_ok=True)