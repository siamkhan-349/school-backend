from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

from .views import ApiListView

urlpatterns = [
    path('', include('config.api_urls')),
    path('test/', ApiListView.as_view(), name='api-test'),
    path('admin/', admin.site.urls),
    path('api/auth/', include('accounts.urls')),
    path('api/', include('students.urls')),
]

if settings.DEBUG:
    # Development only: serve uploaded photos. In production nginx
    # serves MEDIA_ROOT at MEDIA_URL (same /media/ prefix).
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
