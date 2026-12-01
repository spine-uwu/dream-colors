from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import path, include


handler404 = 'config.error_views.not_found'
handler500 = 'config.error_views.server_error'

urlpatterns = [
    path('admin/', admin.site.urls),
    path('', include('api.urls')),
    path('user/',include('users.urls')),
    path('api/',include('products.urls')),
    path('api/cart/',include('cart.urls')),
    path('api/orders/',include('orders.urls')),
    path('api/', include('payments.urls')),
    path('api/admin/analytics/', include('analytics.urls')),
]

if settings.DEBUG:
    urlpatterns += static(
        settings.MEDIA_URL,
        document_root=settings.MEDIA_ROOT
    )