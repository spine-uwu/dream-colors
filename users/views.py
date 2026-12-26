from django.core.exceptions import ValidationError as DjangoValidationError
from django.shortcuts import get_object_or_404, render
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import generics
from rest_framework.exceptions import ValidationError
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.pagination import PageNumberPagination
from .filters import AdminUserFilter
from .permissions import IsAdminReadSuperuserWrite, IsAdminRole, IsSuperUser
from .serializers import (
    AdminSetPasswordSerializer,
    AdminUserCreateSerializer,
    AdminUserSerializer,
    AdminUserUpdateSerializer,
    UserAuditLogSerializer,
    UserModelSerializer,
    UserAddressSerializer,
    PasswordChangeSerializer,
    PasswordForgotSerializer,
    PasswordResetSerializer,
)
from .services import (
    create_user_by_admin,
    reset_password_by_admin,
    update_user_by_admin,
)
from .models import User, UserAddress, UserAuditLog
from rest_framework.generics import CreateAPIView, ListCreateAPIView, RetrieveUpdateDestroyAPIView
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.views import APIView
from django.contrib.auth import authenticate
from rest_framework.response import Response
from rest_framework import status
from rest_framework.authtoken.models import Token
from django.utils import timezone
from .authentication import token_lifetime
from config.throttling import StopAtFirstLimitMixin
from .throttles import (LoginIPHourThrottle,
                        LoginIPThrottle,
                        LoginUsernameHourThrottle,
                        LoginUsernameThrottle,
                        PasswordChangeThrottle,
                        PasswordForgotEmailThrottle,
                        PasswordForgotIPThrottle,
                        PasswordResetThrottle,
                        RegisterThrottle)
from . import passwords

class RegistrationView(CreateAPIView):
    throttle_classes = [RegisterThrottle]
    queryset = User.objects.all()
    serializer_class = UserModelSerializer
    permission_classes = [AllowAny]


class LoginView(StopAtFirstLimitMixin, APIView):
    permission_classes = [AllowAny]
    throttle_classes = [
        LoginIPThrottle,
        LoginUsernameThrottle,
        LoginIPHourThrottle,
        LoginUsernameHourThrottle,
    ]

    def post(self, request):
        data = request.data
        username = data.get('username') if hasattr(data, 'get') else None
        password = data.get('password') if hasattr(data, 'get') else None

        # Anything that is not plain text is simply "invalid credentials"
        # (authenticate() would crash on lists/objects).
        if not isinstance(username, str) or not isinstance(password, str):
            return Response({'error': "Invalid Credentials!"}, status=status.HTTP_401_UNAUTHORIZED)

        user = authenticate(request, username=username, password=password)

        if user is None:
            return Response({'error':"Invalid Credentials!"}, status=status.HTTP_401_UNAUTHORIZED)

        # Replace an expired token; otherwise keep using the current one.
        Token.objects.filter(
            user=user, created__lt=timezone.now() - token_lifetime()
        ).delete()
        token, created = Token.objects.get_or_create(user=user)

        return Response({
            "message":"Login Successful",
            "token":token.key,
            "expires_at": token.created + token_lifetime(),
            "user_id":user.id,
            "username": user.username
        })


class LogoutView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        request.user.auth_token.delete()

        return Response({"message":"Logout Successful"}, status=status.HTTP_200_OK)



class UserAddressListCreateView(ListCreateAPIView):
    serializer_class = UserAddressSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return UserAddress.objects.filter(user=self.request.user)

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)


class UserAddressListView(RetrieveUpdateDestroyAPIView):
    serializer_class = UserAddressSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return UserAddress.objects.filter(user=self.request.user)

    def delete(self,request, *args, **kwargs):
        instance = self.get_object()
        instance.delete()

        addresses = self.get_queryset()
        serializer = self.get_serializer(addresses, many=True)

        return Response(serializer.data, status=status.HTTP_200_OK)

# ==========================================================
# STAFF / USER MANAGEMENT
# Admins can view; only superusers can create or change.
# ==========================================================

def _to_api_error(exc):
    """Convert a Django ValidationError into a DRF ValidationError."""
    if hasattr(exc, "error_dict"):
        return ValidationError(exc.message_dict)

    return ValidationError(exc.messages)


class UserPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100


class AdminUserListCreateView(generics.ListCreateAPIView):
    permission_classes = [IsAuthenticated, IsAdminReadSuperuserWrite]
    pagination_class = UserPagination

    queryset = User.objects.all()
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_class = AdminUserFilter
    search_fields = [
        "username", "email", "phone_number", "first_name", "last_name",
    ]
    ordering_fields = ["date_joined", "username", "last_login", "role"]
    ordering = ["-date_joined", "-id"]

    def get_serializer_class(self):
        if self.request.method == "POST":
            return AdminUserCreateSerializer

        return AdminUserSerializer

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            user = create_user_by_admin(
                request.user, **serializer.validated_data
            )
        except DjangoValidationError as exc:
            raise _to_api_error(exc)

        return Response(
            AdminUserSerializer(user).data, status=status.HTTP_201_CREATED
        )


class AdminUserDetailView(APIView):
    """GET: any admin. PATCH: superusers only (PUT/DELETE not offered)."""

    permission_classes = [IsAuthenticated, IsAdminReadSuperuserWrite]

    def get(self, request, pk):
        user = get_object_or_404(User, pk=pk)

        return Response(AdminUserSerializer(user).data)

    def patch(self, request, pk):
        user = get_object_or_404(User, pk=pk)

        serializer = AdminUserUpdateSerializer(
            user, data=request.data, partial=True
        )
        serializer.is_valid(raise_exception=True)

        try:
            updated = update_user_by_admin(
                request.user, pk, **serializer.validated_data
            )
        except User.DoesNotExist:
            return Response(
                {"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND
            )
        except DjangoValidationError as exc:
            raise _to_api_error(exc)

        return Response(AdminUserSerializer(updated).data)


class AdminUserSetPasswordView(APIView):
    permission_classes = [IsAuthenticated, IsSuperUser]

    def post(self, request, pk):
        get_object_or_404(User, pk=pk)

        serializer = AdminSetPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            reset_password_by_admin(
                request.user, pk, serializer.validated_data["new_password"]
            )
        except User.DoesNotExist:
            return Response(
                {"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND
            )
        except DjangoValidationError as exc:
            raise _to_api_error(exc)

        return Response({"detail": "Password updated. The user must log in again."})


class AdminUserAuditView(generics.ListAPIView):
    permission_classes = [IsAuthenticated, IsAdminRole]
    serializer_class = UserAuditLogSerializer
    pagination_class = UserPagination

    def get_queryset(self):
        get_object_or_404(User, pk=self.kwargs["pk"])

        return UserAuditLog.objects.filter(
            target_id=self.kwargs["pk"]
        ).select_related("actor")


# ==========================================================
# PASSWORD CHANGE AND RESET
# ==========================================================

class PasswordChangeView(APIView):
    """Signed-in user changes their own password. Other sessions are signed
    out; the response carries a fresh token for this one."""

    permission_classes = [IsAuthenticated]
    throttle_classes = [PasswordChangeThrottle]

    def post(self, request):
        serializer = PasswordChangeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            token = passwords.change_password(
                request.user,
                serializer.validated_data["old_password"],
                serializer.validated_data["new_password"],
            )
        except DjangoValidationError as exc:
            raise _to_api_error(exc)

        return Response({
            "detail": "Password changed. Your other devices were signed out.",
            "token": token.key,
            "expires_at": token.created + token_lifetime(),
        })


class PasswordForgotView(APIView):
    """Always answers the same way, whether or not the account exists."""

    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [PasswordForgotIPThrottle, PasswordForgotEmailThrottle]

    def post(self, request):
        serializer = PasswordForgotSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        passwords.request_password_reset(serializer.validated_data["email"])

        return Response({
            "detail": "If an account exists for that email, a reset link has been sent."
        })


class PasswordResetView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [PasswordResetThrottle]

    def post(self, request):
        serializer = PasswordResetSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            passwords.reset_password(
                serializer.validated_data["uid"],
                serializer.validated_data["token"],
                serializer.validated_data["new_password"],
            )
        except passwords.InvalidResetLink:
            return Response(
                {"detail": passwords.INVALID_LINK},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except DjangoValidationError as exc:
            raise _to_api_error(exc)

        return Response({"detail": "Password updated. You can now log in."})

