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
from django.contrib.auth import views as auth_views
from . import views
from .forms import StrongSetPasswordForm

app_name = 'accounts'

urlpatterns = [
    # --- Authentication ---
    path('login/',    views.login_view,  name='login'),
    path(
        'verify-otp/',
        views.verify_otp_view,
        name='verify_otp'
    ),

    path(
        'resend-otp/',
        views.resend_otp_view,
        name='resend_otp'
    ),
    path(
    "delete-account/",
    views.delete_account,
    name="delete_account",
),

    path('logout/',   views.logout_view, name='logout'),
    path('register/', views.register_view, name='register'),
    path('verify-email/<str:token>/', views.verify_email_view, name='verify_email'),

    # --- Forgot Password (4-step flow) ---
    # Step 1: User enters their email address
    path(
        'password-reset/',
        auth_views.PasswordResetView.as_view(
            template_name='accounts/password_reset.html',
            email_template_name='accounts/password_reset_email.html',
            subject_template_name='accounts/password_reset_subject.txt',
            success_url='/accounts/password-reset/done/',
        ),
        name='password_reset',
    ),
    # Step 2: "Check your email" confirmation page
    path(
        'password-reset/done/',
        auth_views.PasswordResetDoneView.as_view(
            template_name='accounts/password_reset_done.html',
        ),
        name='password_reset_done',
    ),
    # Step 3: User clicks the link in the email and sets a new password
    path(
        'password-reset/confirm/<uidb64>/<token>/',
        auth_views.PasswordResetConfirmView.as_view(
            template_name='accounts/password_reset_confirm.html',
            success_url='/accounts/password-reset/complete/',
            form_class=StrongSetPasswordForm,
        ),
        name='password_reset_confirm',
    ),
    # Step 4: "Password changed successfully" page
    path(
        'password-reset/complete/',
        auth_views.PasswordResetCompleteView.as_view(
            template_name='accounts/password_reset_complete.html',
        ),
        name='password_reset_complete',
    ),

    # --- Profile ---
    path('profile/',                  views.profile_view,        name='profile'),
    path('profile/change-password/',  views.change_password_view, name='change_password'),

    # --- Admin: User Approvals ---
    path('approvals/',                          views.pending_approvals_view, name='pending_approvals'),
    path('approvals/approve/<int:user_id>/',    views.approve_user_view,      name='approve_user'),
    path('approvals/reject/<int:user_id>/',     views.reject_user_view,       name='reject_user'),
    path('approvals/suspend/<int:user_id>/',    views.suspend_user_view,      name='suspend_user'),
    path('approvals/unsuspend/<int:user_id>/',  views.unsuspend_user_view,    name='unsuspend_user'),
    path('approvals/delete/<int:user_id>/',     views.delete_user_view,       name='delete_user'),
    path('approvals/detail/<int:user_id>/',              views.user_detail_view,          name='user_detail'),
    path('approvals/properties/<int:property_id>/approve/', views.approve_property_view, name='approve_property'),
    path('approvals/properties/<int:property_id>/reject/',  views.reject_property_view,  name='reject_property'),
    path('profile/properties/add/', views.profile_view, name='add_property'),
    path('approvals/reset-password/<int:user_id>/',      views.admin_reset_password_view, name='admin_reset_password'),
    path('send-email-otp/',                     views.send_email_otp_view,    name='send_email_otp'),
    path("admin/properties/",                   views.admin_properties_view,  name="admin_properties",),
    path("admin/properties/add/",               views.admin_property_add_view,name="admin_property_add",),
    path("admin/properties/<int:property_id>/transfer/",views.admin_property_transfer_view, name="admin_property_transfer",),
]
