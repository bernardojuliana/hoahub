"""
FILE: hoahub/urls.py
WHAT IT IS: Root URL configuration for the HOA Hub project
WHAT IT DOES: Maps incoming URL paths to the correct app's URL file
WHY IT EXISTS: Django uses this as the entry point for all URL routing

How URLs work in Django:
  1. A request comes in (e.g., /payments/submit/)
  2. Django checks this file first
  3. It finds a match and forwards to the correct app's urls.py
  4. That app's urls.py then maps it to the right view function
  testingtest
"""

from django.contrib import admin
from django.urls import path, include
from django.shortcuts import redirect
from django.conf import settings
from django.conf.urls.static import static
from hoahub.hcheck import hv

# --- SECTION: Custom Error Handlers ---
# Purpose: Show friendly custom pages for 403 and 404 errors
# NOTE: These only activate when DEBUG = False in production
handler403 = 'django.views.defaults.permission_denied'
handler404 = 'django.views.defaults.page_not_found'

# --- SECTION: URL Patterns ---
# Purpose: Connect each URL prefix to its matching app's URL file.

urlpatterns = [
    # Django's built-in admin panel (for superusers only)
    path('admin/', admin.site.urls),

    # HOA Hub app URLs — each app handles its own sub-routes
    path('accounts/', include('accounts.urls')),     # Login, register, profile
    path('dashboard/', include('dashboard.urls')),   # Role-based dashboards
    path('assets/', include('assets.urls')),         # Asset inventory & borrowing
    path('payments/', include('payments.urls')),     # Dues and payment submissions
    path('bookings/', include('bookings.urls')),     # Amenity reservations
    path('community/', include('community.urls')),   # Announcements, complaints

    # Redirect the root URL (/) to the dashboard
    path('', lambda request: redirect('dashboard:home'), name='root'),
    path('hv/', hv),
]

# --- SECTION: Media File Serving (Development Only) ---
# Purpose: In development, Django needs to serve uploaded files (photos, PDFs, etc.)
# NOTE: In production, a proper web server (Nginx/Apache) handles media files instead.
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)
