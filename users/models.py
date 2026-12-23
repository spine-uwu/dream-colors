from django.core.validators import RegexValidator
from django.db import models
from django.utils import timezone
from django.contrib.auth.models import AbstractUser

class User(AbstractUser):
    class Role(models.TextChoices):
        CUSTOMER = "CUSTOMER", "Customer"
        ADMIN = "ADMIN", "Admin"
        SELLER = "SELLER", "Seller"

    email = models.EmailField(unique=True, max_length=256)
    phone_number = models.CharField(max_length=13, null=True, unique=True)
    role = models.CharField(max_length=10, choices=Role.choices, default=Role.CUSTOMER)
    dob = models.DateField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.username

class UserAddress(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="addresses")
    address_details = models.TextField(max_length=256)
    city = models.CharField(max_length=100)
    # Delivery contact number, stored as 01XXXXXXXXX. Blank only for
    # addresses created before this field existed; checkout rejects them.
    phone_number = models.CharField(
        max_length=11,
        blank=True,
        default="",
        validators=[
            RegexValidator(
                regex=r"^01[3-9]\d{8}$",
                message="Enter a valid Bangladeshi mobile number (01XXXXXXXXX).",
            )
        ],
    )

    def __str__(self):
        return self.city



class UserAuditLog(models.Model):
    """Who changed which account, and how. Never stores passwords."""

    class Action(models.TextChoices):
        CREATED = "CREATED", "Account created"
        ROLE_CHANGED = "ROLE_CHANGED", "Role changed"
        ACTIVATED = "ACTIVATED", "Account activated"
        DEACTIVATED = "DEACTIVATED", "Account deactivated"
        PROFILE_UPDATED = "PROFILE_UPDATED", "Profile updated"
        PASSWORD_RESET = "PASSWORD_RESET", "Password reset by an administrator"
        PASSWORD_CHANGED = "PASSWORD_CHANGED", "Password changed by the user"
        PASSWORD_RESET_BY_USER = "PASSWORD_RESET_BY_USER", "Password reset by email link"

    actor = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        related_name="audit_actions",
    )
    target = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        related_name="audit_entries",
    )
    # Snapshot, so the entry stays readable if the account is ever removed.
    target_username = models.CharField(max_length=150)
    action = models.CharField(max_length=30, choices=Action.choices)
    # {"role": ["CUSTOMER", "ADMIN"]} -> [old, new]
    changes = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["target", "-created_at"]),
        ]

    def __str__(self):
        return f"{self.action} {self.target_username}"
