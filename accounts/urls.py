"""
FILE: accounts/urls.py
WHAT IT IS: URL routes for the accounts app
WHAT IT DOES: Maps URL paths to view functions for login, logout, register, and profile
WHY IT EXISTS: Keeps account-related URLs organized in one place

Routes defined here:
  /accounts/login/      → login view
  /accounts/logout/     → logout view
  /accounts/register/   → registration view
  /accounts/profile/    → profile view
  /accounts/approve/    → admin: list of pending user approvals
"""

from django.urls import path

# Import will be added in Phase 2 when views are created
# from . import views

# Placeholder — will be filled in Phase 2
app_name = 'accounts'

urlpatterns = [
    # Phase 2 will add:
    # path('login/', views.login_view, name='login'),
    # path('logout/', views.logout_view, name='logout'),
    # path('register/', views.register_view, name='register'),
    # path('profile/', views.profile_view, name='profile'),
    # path('approve/', views.pending_approvals_view, name='approve'),
]
