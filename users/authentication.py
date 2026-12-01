from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from rest_framework.authentication import TokenAuthentication
from rest_framework.exceptions import AuthenticationFailed


def token_lifetime():
    return timedelta(days=settings.AUTH_TOKEN_TTL_DAYS)


class ExpiringTokenAuthentication(TokenAuthentication):
    """DRF token authentication whose tokens expire after AUTH_TOKEN_TTL_DAYS.

    An expired token is deleted and the client must log in again, which
    issues a fresh one. (Plain DRF tokens never expire.)
    """

    def authenticate_credentials(self, key):
        user, token = super().authenticate_credentials(key)

        if timezone.now() - token.created > token_lifetime():
            token.delete()
            raise AuthenticationFailed("Token has expired. Please log in again.")

        return user, token