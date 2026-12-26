from config.throttling import BodyFieldThrottle, IPScopeThrottle, UserScopeThrottle


class LoginIPThrottle(IPScopeThrottle):
    """Login attempts per client IP address, per minute."""

    scope = "login"


class LoginIPHourThrottle(IPScopeThrottle):
    """The same, per hour: slows brute force that stays under the minute cap."""

    scope = "login_hour"


class LoginUsernameThrottle(BodyFieldThrottle):
    """Login attempts per submitted username, so one account cannot be
    brute-forced from many IP addresses."""

    scope = "login_user"
    field = "username"


class LoginUsernameHourThrottle(BodyFieldThrottle):
    """The same, per hour."""

    scope = "login_user_hour"
    field = "username"


class RegisterThrottle(IPScopeThrottle):
    """Account creation per client IP address."""

    scope = "register"


class PasswordChangeThrottle(UserScopeThrottle):
    """Password changes per signed-in user (guards the old password)."""

    scope = "password_change"


class PasswordForgotIPThrottle(IPScopeThrottle):
    """Reset-email requests per client IP address."""

    scope = "password_forgot_ip"


class PasswordForgotEmailThrottle(BodyFieldThrottle):
    """Reset emails per address, so nobody can flood an inbox."""

    scope = "password_forgot_email"
    field = "email"


class PasswordResetThrottle(IPScopeThrottle):
    """Reset attempts per client IP address."""

    scope = "password_reset"