import re

from django.core.exceptions import ValidationError

# Accepts 01XXXXXXXXX, 8801XXXXXXXXX and +8801XXXXXXXXX (operator codes 013-019).
_BD_MOBILE = re.compile(r"^(?:\+?880|0)(1[3-9]\d{8})$")


def normalize_bd_mobile(value):
    """Return a Bangladeshi mobile number as 01XXXXXXXXX or raise ValidationError."""
    cleaned = re.sub(r"[\s\-]", "", value or "")
    match = _BD_MOBILE.match(cleaned)

    if match is None:
        raise ValidationError(
            "Enter a valid Bangladeshi mobile number (e.g. 01712345678)."
        )

    return "0" + match.group(1)
