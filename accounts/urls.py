"""
FILE: accounts/urls.py
WHAT IT IS: URL routes for the accounts app
WHAT IT DOES: Maps URL paths to view functions for login, logout, register, and profile
WHY IT EXISTS: Keeps all account-related URLs organized in one place

Routes defined here:
  /accounts/login/               → login page
  /accounts/logout/              → logout (POST only)
  /accounts/register/            → new user registration
  /accounts/profile/             → view/edit your own profile
  /accounts/approvals/           → admin: list of pending approvals
  /accounts/approvals/approve/1/ → admin: approve user with id=1
  /accounts/approvals/reject/1/  → admin: reject user with id=1
"""

from django.urls import path
from . import views

app_name = 'accounts'

urlpatterns = [
    # --- Authentication ---
    path('login/',    views.login_view,  name='login'),
    path('logout/',   views.logout_view, name='logout'),
    path('register/', views.register_view, name='register'),

    # --- Profile ---
    path('profile/',                  views.profile_view,        name='profile'),
    path('profile/change-password/',  views.change_password_view, name='change_password'),

    # --- Admin: User Approvals ---
    path('approvals/',                          views.pending_approvals_view, name='pending_approvals'),
    path('approvals/approve/<int:user_id>/',    views.approve_user_view,      name='approve_user'),
    path('approvals/reject/<int:user_id>/',     views.reject_user_view,       name='reject_user'),
    path('approvals/suspend/<int:user_id>/',    views.suspend_user_view,      name='suspend_user'),
    path('approvals/unsuspend/<int:user_id>/',  views.unsuspend_user_view,    name='unsuspend_user'),
    path('approvals/detail/<int:user_id>/',              views.user_detail_view,          name='user_detail'),
    path('approvals/reset-password/<int:user_id>/',      views.admin_reset_password_view, name='admin_reset_password'),
]
