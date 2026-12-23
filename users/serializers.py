from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers
from .models import User, UserAddress, UserAuditLog
from .validators import normalize_bd_mobile


class IdentityValidationMixin:
    """Shared username/email/phone rules.

    * username and email are unique ignoring case; email is stored lowercase
    * phone numbers must be Bangladeshi mobiles, stored as 01XXXXXXXXX
    """

    def _other_users(self):
        queryset = User.objects.all()

        if self.instance is not None:
            queryset = queryset.exclude(pk=self.instance.pk)

        return queryset

    def validate_username(self, value):
        if self._other_users().filter(username__iexact=value).exists():
            raise serializers.ValidationError(
                "A user with that username already exists."
            )

        return value

    def validate_email(self, value):
        value = value.strip().lower()

        if self._other_users().filter(email__iexact=value).exists():
            raise serializers.ValidationError(
                "A user with that email already exists."
            )

        return value

    def validate_phone_number(self, value):
        if value in (None, ""):
            return None

        try:
            value = normalize_bd_mobile(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages)

        if self._other_users().filter(phone_number=value).exists():
            raise serializers.ValidationError(
                "A user with that phone number already exists."
            )

        return value


class UserModelSerializer(IdentityValidationMixin, serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, required = True, min_length = 8)
    phone_number = serializers.CharField(
        max_length=20, required=False, allow_null=True
    )

    class Meta:
        model = User
        fields = [
            'id',
            'username',
            'email',
            'password',
            'phone_number',
            'role',
            'dob',
            'created_at',
            'updated_at',
        ]
        # `role` must never be client-writable: registration is public, so a
        # writable role would let anyone create an ADMIN account.
        read_only_fields = ['id', 'role', 'created_at', 'updated_at']

    def validate(self, attrs):
        # Apply the project's AUTH_PASSWORD_VALIDATORS (common passwords,
        # similarity to username/email, ...) not just a minimum length.
        candidate = User(
            username=attrs.get("username", ""),
            email=attrs.get("email", ""),
        )

        try:
            validate_password(attrs["password"], candidate)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"password": list(exc.messages)})

        return attrs

    def create(self, validated_data):
        user = User(**validated_data)
        user.set_password(validated_data["password"])
        user.save()
        return user

class UserAddressSerializer(serializers.ModelSerializer):
    phone_number = serializers.CharField(max_length=20)

    class Meta:
        model = UserAddress
        fields = [
            'id',
            'address_details',
            'city',
            'phone_number',
        ]
        read_only_fields = ['id']

    def validate_phone_number(self, value):
        try:
            return normalize_bd_mobile(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages)


# ==========================================================
# STAFF / USER MANAGEMENT (superusers write, admins read)
# ==========================================================

class AdminUserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = [
            "id",
            "username",
            "email",
            "phone_number",
            "first_name",
            "last_name",
            "role",
            "is_active",
            "is_superuser",
            "date_joined",
            "last_login",
        ]
        read_only_fields = fields


class AdminUserCreateSerializer(
    IdentityValidationMixin, serializers.ModelSerializer
):
    password = serializers.CharField(write_only=True, trim_whitespace=False)
    role = serializers.ChoiceField(choices=User.Role.choices)
    phone_number = serializers.CharField(
        max_length=20, required=False, allow_null=True
    )

    class Meta:
        model = User
        fields = [
            "username",
            "email",
            "password",
            "first_name",
            "last_name",
            "phone_number",
            "role",
        ]
        extra_kwargs = {
            "first_name": {"required": False},
            "last_name": {"required": False},
        }


class AdminUserUpdateSerializer(
    IdentityValidationMixin, serializers.ModelSerializer
):
    """Always used with partial=True. is_superuser/is_staff are not
    writable here, so privileges cannot be escalated through this API."""

    role = serializers.ChoiceField(choices=User.Role.choices, required=False)
    phone_number = serializers.CharField(
        max_length=20, required=False, allow_null=True
    )

    class Meta:
        model = User
        fields = [
            "first_name",
            "last_name",
            "email",
            "phone_number",
            "role",
            "is_active",
        ]


class AdminSetPasswordSerializer(serializers.Serializer):
    new_password = serializers.CharField(write_only=True, trim_whitespace=False)


class UserAuditLogSerializer(serializers.ModelSerializer):
    actor_username = serializers.CharField(
        source="actor.username", default=None, read_only=True
    )

    class Meta:
        model = UserAuditLog
        fields = [
            "id",
            "action",
            "actor_username",
            "target_username",
            "changes",
            "created_at",
        ]
        read_only_fields = fields

# ==========================================================
# PASSWORD CHANGE AND RESET
# ==========================================================

class PasswordChangeSerializer(serializers.Serializer):
    old_password = serializers.CharField(write_only=True, trim_whitespace=False)
    new_password = serializers.CharField(write_only=True, trim_whitespace=False)


class PasswordForgotSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)


class PasswordResetSerializer(serializers.Serializer):
    uid = serializers.CharField(max_length=40)
    token = serializers.CharField(max_length=100)
    new_password = serializers.CharField(write_only=True, trim_whitespace=False)