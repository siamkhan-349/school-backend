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
]

# Serve uploaded media in dev AND production. Render has no nginx, so Django
# itself answers /media/ paths with MEDIA_ROOT files (fine at school traffic
# with gunicorn). Storage-backed files bypass this route entirely — they live
# in object storage and photo_url() hands out the bucket URL — whereas this
# keeps existing disk rows (and laptop development) readable.
urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
