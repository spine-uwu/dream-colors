from django.conf import settings
from django.core.checks import Warning, register


@register()
def password_reset_configuration(app_configs, **kwargs):
    problems = []

    if not settings.DEBUG and not settings.PASSWORD_RESET_FRONTEND_URL.startswith("https://"):
        problems.append(Warning(
            "PASSWORD_RESET_FRONTEND_URL should be an https:// URL in "
            "production: reset links are sent by email.",
            id="users.W001",
        ))

    if not settings.DEBUG and settings.EMAIL_BACKEND.endswith("console.EmailBackend"):
        problems.append(Warning(
            "EMAIL_BACKEND is the console backend while DEBUG is off: "
            "password reset emails would only be printed, never sent. "
            "Configure SMTP (see .env.production.example).",
            id="users.W002",
        ))

    return problems