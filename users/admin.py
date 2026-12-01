from django.contrib import admin
from .models import User, UserAuditLog
from django.contrib.auth.admin import UserAdmin


class CustomUserAdmin(UserAdmin):
    model = User

    list_display = (
        'username',
        'password',
        'email',
        'phone_number',
        'role',
        'is_active',
    )

    list_filter = (
        'role',
        'is_active',

    )

admin.site.register(User, CustomUserAdmin)


@admin.register(UserAuditLog)
class UserAuditLogAdmin(admin.ModelAdmin):
    """The audit trail is append-only."""

    list_display = ("created_at", "action", "target_username", "actor")
    list_filter = ("action",)
    search_fields = ("target_username",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False