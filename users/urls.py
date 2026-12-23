from django.urls import path
from .views import (
    AdminUserAuditView,
    AdminUserDetailView,
    AdminUserListCreateView,
    AdminUserSetPasswordView,
    LoginView,
    LogoutView,
    RegistrationView,
    UserAddressListCreateView,
    UserAddressListView,
    PasswordChangeView,
    PasswordForgotView,
    PasswordResetView
)

urlpatterns = [
    path('register/', RegistrationView.as_view(), name='Register'),
    path('login/', LoginView.as_view(), name='login'),
    path('logout/', LogoutView.as_view(), name='logout'),
    path('addresses/', UserAddressListCreateView.as_view(), name='create_address'),
    path('addresses/<int:pk>/', UserAddressListView.as_view(), name='rud_adress'),

    # Staff / user management (admins read, superusers write)
    path('admin/users/', AdminUserListCreateView.as_view(), name='admin-user-list'),
    path('admin/users/<int:pk>/', AdminUserDetailView.as_view(), name='admin-user-detail'),
    path('admin/users/<int:pk>/set-password/', AdminUserSetPasswordView.as_view(), name='admin-user-set-password'),
    path('admin/users/<int:pk>/audit/', AdminUserAuditView.as_view(), name='admin-user-audit'),
    path('password/change/', PasswordChangeView.as_view(), name='password-change'),
    path('password/forgot/', PasswordForgotView.as_view(), name='password-forgot'),
    path('password/reset/', PasswordResetView.as_view(), name='password-reset'),
]