from django.test import SimpleTestCase, override_settings

from users.checks import password_reset_configuration

GOOD = dict(DEBUG=False, PASSWORD_RESET_FRONTEND_URL="https://app.example.com/reset-password",
            EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend")


def ids(problems):
    return sorted(p.id for p in problems)


class PasswordResetCheckTests(SimpleTestCase):

    def test_a_correct_production_setup_is_clean(self):
        with override_settings(**GOOD):
            self.assertEqual(password_reset_configuration(None), [])

    def test_an_http_link_base_is_a_warning_in_production(self):
        with override_settings(**{**GOOD, "PASSWORD_RESET_FRONTEND_URL": "http://app.example.com/reset"}):
            self.assertEqual(ids(password_reset_configuration(None)), ["users.W001"])

    def test_console_email_in_production_is_a_warning(self):
        with override_settings(**{**GOOD, "EMAIL_BACKEND": "django.core.mail.backends.console.EmailBackend"}):
            self.assertEqual(ids(password_reset_configuration(None)), ["users.W002"])

    def test_development_may_use_http_and_the_console(self):
        with override_settings(DEBUG=True, PASSWORD_RESET_FRONTEND_URL="http://localhost:5173/reset",
                               EMAIL_BACKEND="django.core.mail.backends.console.EmailBackend"):
            self.assertEqual(password_reset_configuration(None), [])