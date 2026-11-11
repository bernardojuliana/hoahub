"""
FILE: dashboard/urls.py
WHAT IT IS: URL routes for the dashboard app
WHAT IT DOES: Maps URL paths to dashboard and report views
WHY IT EXISTS: The dashboard is the first page users see after login

Routes defined here:
  /dashboard/              → root redirect
  /dashboard/home/         → role-based dashboard
  /dashboard/reports/      → admin: reports overview
  /dashboard/reports/payments/export/  → export payment summary CSV
  /dashboard/reports/assets/export/    → export asset usage CSV
  /dashboard/reports/bookings/export/  → export bookings history CSV
"""

from django.urls import path
from . import views
from .global_search import global_search

app_name = 'dashboard'

urlpatterns = [
    path('search/', global_search, name='global_search'),
    path('',       views.index_redirect, name='index'),
    path('home/',  views.dashboard_home, name='home'),
    path('tutorial/', views.tutorial,   name='tutorial'),

    # --- Reports (admin only) ---
    path('reports/',                         views.reports_home,            name='reports_home'),
    path('reports/payments/export/',         views.export_payments_csv,     name='export_payments_csv'),
    path('reports/assets/export/',           views.export_assets_csv,       name='export_assets_csv'),
    path('reports/bookings/export/',         views.export_bookings_csv,     name='export_bookings_csv'),
]
