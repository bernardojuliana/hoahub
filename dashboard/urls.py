"""
FILE: dashboard/urls.py
WHAT IT IS: URL routes for the dashboard app
WHAT IT DOES: Maps URL paths to dashboard view functions
WHY IT EXISTS: The dashboard is the first page users see after login — routes defined here

Routes defined here:
  /dashboard/       → role-based dashboard (Admin or Member view)
  / (root)          → redirects to /dashboard/
"""

from django.urls import path
from . import views

app_name = 'dashboard'

urlpatterns = [
    # Root redirect to dashboard
    path('', views.index_redirect, name='index'),
    path('home/', views.dashboard_home, name='home'),
]
