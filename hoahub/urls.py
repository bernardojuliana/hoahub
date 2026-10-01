"""
FILE: hoahub/urls.py

WHAT IT IS: Root URL configuration for the HOA Hub project

WHAT IT DOES: Maps incoming URL paths to the correct app's URL file

WHY IT EXISTS: Django uses this as the entry point for all URL routing
"""

from django.contrib import admin
from django.urls import path, include
from django.shortcuts import redirect
from django.conf import settings
from django.conf.urls.static import static
from django.views.generic import RedirectView
from hoahub.hcheck import hv



# --- SECTION: Custom Error Handlers ---
handler403 = 'django.views.defaults.permission_denied'
handler404 = 'django.views.defaults.page_not_found'


# --- SECTION: URL Patterns ---
urlpatterns = [

    path('favicon.ico', RedirectView.as_view(url=static('images/house-icon.png'))),
    # Django's built-in admin panel
    path('admin/', admin.site.urls),

    # HOA Hub app URLs
    path('accounts/', include('accounts.urls')),
    path('dashboard/', include('dashboard.urls')),
    path('assets/', include('assets.urls')),
    path('payments/', include('payments.urls')),
    path('bookings/', include('bookings.urls')),
    path('community/', include('community.urls')),
    path('activity/', include('activity.urls')),

    # Redirect the root URL to the dashboard
    path('', lambda request: redirect('dashboard:home'), name='root'),

    path('hv/', hv),
]


# --- SECTION: Media File Serving ---
if settings.DEBUG:
    urlpatterns += static(
        settings.MEDIA_URL,
        document_root=settings.MEDIA_ROOT
    )

    urlpatterns += static(
        settings.STATIC_URL,
        document_root=settings.STATIC_ROOT
    )