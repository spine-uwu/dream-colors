import re

from django.core.exceptions import ValidationError
from django.utils.text import slugify

SLUG_MAX_LENGTH = 120

# lowercase letters and digits separated by single hyphens
SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def validate_slug_format(value):
    if not SLUG_PATTERN.match(value or ""):
        raise ValidationError(
            "Use only lowercase letters, digits and single hyphens "
            "(e.g. red-silk-saree)."
        )


def generate_unique_slug(model, name, fallback=None):
    """Build a unique slug from a name.

    Names with no ASCII letters or digits (e.g. Bangla) fall back to the
    model name ("product", "category", ...). A numeric suffix keeps it
    unique: red-saree, red-saree-2, red-saree-3 ...
    """
    base = slugify(name or "")[:SLUG_MAX_LENGTH].strip("-")
    base = base or fallback or model.__name__.lower()

    existing = set(
        model.objects.filter(slug__startswith=base).values_list(
            "slug", flat=True
        )
    )

    candidate = base
    counter = 2

    while candidate in existing:
        suffix = f"-{counter}"
        candidate = f"{base[:SLUG_MAX_LENGTH - len(suffix)].rstrip('-')}{suffix}"
        counter += 1

    return candidate