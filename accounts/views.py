"""
FILE: accounts/views.py
WHAT IT IS: View functions for the accounts app
WHAT IT DOES: Handles user registration, login, logout, profile, and admin approvals
WHY IT EXISTS: Each URL the user visits needs a view function to process the request
               and return the right HTML page or redirect.

Views defined here:
  - register_view          → new user sign-up page
  - login_view             → login page with role-based redirect
  - logout_view            → logs out and redirects to login
  - profile_view           → view and edit your own profile
  - pending_approvals_view → admin only: list of users waiting for approval
  - approve_user_view      → admin only: approve a pending user
  - reject_user_view       → admin only: reject/delete a pending user
  - suspend_user_view      → admin only: suspend an active approved user
  - unsuspend_user_view    → admin only: reactivate a suspended user
  - user_detail_view       → admin only: view full profile of any user
"""

import requests
import math
import time
from django.conf import settings
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.core.cache import cache
from django.core.paginator import Paginator
from django.core import signing
from django.template.loader import render_to_string
from django.urls import reverse
from django.http import HttpResponse

from .models import CustomUser, UserRole
from .forms import RegistrationForm, ProfileEditForm, StrongPasswordChangeForm, StrongSetPasswordForm
from community.services import notify_admins, notify_user


# --- SECTION: Helper — Admin Access Check ---
# Purpose: A reusable check to block non-admins from admin-only pages.
# If the user is not an admin, redirect them to their dashboard with an error.

def admin_required(view_func):
    """
    Decorator that checks if the logged-in user has the ADMIN role.
    If not, they are redirected to the dashboard with an error message.

    Usage: Place @admin_required above any view that only admins should access.
    """
    def wrapper(request, *args, **kwargs):
        # First make sure they are logged in
        if not request.user.is_authenticated:
            return redirect('accounts:login')

        # Then check if they are an admin
        # IMPORTANT: This prevents homeowners/tenants from accessing admin pages
        if request.user.role != UserRole.ADMIN:
            messages.error(request, "You do not have permission to access that page.")
            return redirect('dashboard:home')

        return view_func(request, *args, **kwargs)

    # Preserve the original function name (needed for Django's URL resolver)
    wrapper.__name__ = view_func.__name__
    return wrapper


# --- SECTION: Registration View ---
# Purpose: Show the sign-up form and create a new (unapproved) user account.

def register_view(request):
    """
    Handles new user registration.

    GET  → Show the blank registration form
    POST → Validate the form, create the user (inactive until admin approves),
           show a success message, redirect to login page

    NOTE: New users are created with is_approved=False and is_active=False.
          They cannot log in until an admin approves their account.
    """

    # If the user is already logged in, send them to the dashboard
    if request.user.is_authenticated:
        return redirect('dashboard:home')

    if request.method == 'POST':
        form = RegistrationForm(request.POST, request.FILES)

        if form.is_valid():
            new_user = form.save(commit=False)
            new_user.is_active = False
            new_user.is_approved = False
            new_user.email_verified = False
            new_user.save()

            # Generate a signed token containing the user's PK (expires in 24 h)
            token = signing.dumps(new_user.pk, salt='email-verification')
            verification_url = request.build_absolute_uri(
                reverse('accounts:verify_email', kwargs={'token': token})
            )

            email_body = render_to_string('accounts/email_verification.txt', {
                'user': new_user,
                'verification_url': verification_url,
            })

            response = requests.post(
                'https://api.resend.com/emails',
                headers={
                    'Authorization': f'Bearer {settings.RESEND_API_KEY}',
                    'Content-Type': 'application/json',
                },
                json={
                    'from': 'HOA Hub <no-reply@delnaciavillage.com>',                    'to': [new_user.email],
                    'subject': 'HOA Hub — Verify your email address',
                    'text': email_body,
                },
                timeout=15,
            )

            response.raise_for_status()

            return render(request, 'accounts/email_verification_sent.html', {
                'email': new_user.email,
            })

    else:
        form = RegistrationForm()

    return render(request, 'accounts/register.html', {'form': form})


# --- SECTION: Email Verification View ---
# Purpose: Confirm the user's email address via a signed token sent to their inbox.

def verify_email_view(request, token):
    try:
        user_pk = signing.loads(token, salt='email-verification', max_age=86400)
    except signing.SignatureExpired:
        messages.error(request, "That verification link has expired. Please register again.")
        return redirect('accounts:register')
    except signing.BadSignature:
        messages.error(request, "Invalid verification link.")
        return redirect('accounts:register')

    user = get_object_or_404(CustomUser, pk=user_pk)

    if user.email_verified:
        messages.info(request, "Your email is already verified. Please wait for admin approval.")
        return redirect('accounts:login')

    user.email_verified = True
    user.save()
    notify_admins(
        "New registration pending approval",
        f"{user.get_full_name() or user.username} has verified their email and is waiting for approval.",
        reverse('accounts:pending_approvals'),
    )

    messages.success(
        request,
        "Email verified! Your account is now pending admin approval. "
        "You will be notified once it is activated."
    )
    return redirect('accounts:login')


# --- SECTION: Login View ---
# Purpose: Authenticate the user and redirect them to the right dashboard.

def login_view(request):
    """
    Handles user login.

    GET  → Show the login form
    POST → Validate credentials, check approval status, log in, redirect by role

    Role-based redirect:
      ADMIN     → /dashboard/home/ (admin dashboard)
      HOMEOWNER → /dashboard/home/ (member dashboard)
      TENANT    → /dashboard/home/ (member dashboard)

    The dashboard/views.py then checks the role and shows the right template.
    """

    # If already logged in, go to dashboard
    if request.user.is_authenticated:
        return redirect('dashboard:home')

    _MAX_ATTEMPTS   = 3
    _LOCKOUT_SECS   = 15 * 60  # 900 seconds = 15 minutes

    if request.method == 'POST':
        username = request.POST.get('username', '').strip()
        password = request.POST.get('password', '').strip()

        _attempts_key = f'login_attempts_{username.lower()}'
        _locked_key   = f'login_locked_{username.lower()}'

        # --- Lockout check ---
        locked_until = cache.get(_locked_key)
        if locked_until:
            remaining = int(locked_until - time.time())
            if remaining > 0:
                mins = math.ceil(remaining / 60)
                messages.error(
                    request,
                    f"Too many failed login attempts. "
                    f"Please try again in {mins} minute(s)."
                )
                return redirect('accounts:login')
            else:
                cache.delete(_locked_key)
                cache.delete(_attempts_key)

        # Authenticate checks username + password against the database.
        # NOTE: Django's default backend skips inactive (is_active=False) users,
        # so suspended accounts return None here — we handle that case below.
        user = authenticate(request, username=username, password=password)

        if user is not None:
            # Successful auth — clear any previous failed-attempt counters
            cache.delete(_locked_key)
            cache.delete(_attempts_key)

            # Block login if email hasn't been verified yet
            if not user.email_verified:
                messages.warning(
                    request,
                    "Please verify your email address before logging in. "
                    "Check your inbox for the verification link."
                )
                return redirect('accounts:login')

            # Check if the admin has approved this account
            if not user.is_approved:
                messages.warning(
                    request,
                    "Your account is pending admin approval. "
                    "Please wait for the HOA admin to activate your account."
                )
                return redirect('accounts:login')

            # Everything checks out — log the user in
            login(request, user)

            # Remember Me: if unchecked, expire the session when the browser closes.
            # If checked, keep the session alive for 30 days (2592000 seconds).
            if request.POST.get('remember_me'):
                request.session.set_expiry(2592000)  # 30 days
            else:
                request.session.set_expiry(0)  # expires on browser close

            messages.success(request, f"Welcome back, {user.get_full_name() or user.username}!")

            # Redirect to the dashboard (dashboard view handles role-based display)
            return redirect('dashboard:home')

        else:
            # authenticate() returned None — wrong credentials OR inactive account.
            # Check for suspended state first (don't count as a failed attempt).
            try:
                matched = CustomUser.objects.get(username=username)
                if matched.is_approved and not matched.is_active:
                    messages.error(
                        request,
                        "Your account has been suspended. "
                        "Please contact the HOA administrator for assistance."
                    )
                    return redirect('accounts:login')
            except CustomUser.DoesNotExist:
                pass

            # Wrong credentials — increment failed attempt counter
            attempts = (cache.get(_attempts_key) or 0) + 1
            cache.set(_attempts_key, attempts, _LOCKOUT_SECS)

            if attempts >= _MAX_ATTEMPTS:
                cache.set(_locked_key, time.time() + _LOCKOUT_SECS, _LOCKOUT_SECS)
                messages.error(
                    request,
                    "Too many failed login attempts. "
                    "Your account has been locked for 15 minutes."
                )
            else:
                remaining_attempts = _MAX_ATTEMPTS - attempts
                messages.error(
                    request,
                    f"Invalid username or password. "
                    f"You have {remaining_attempts} attempt(s) remaining before a 15-minute lockout."
                )

        return HttpResponse("LOGIN VIEW WORKS")

# --- SECTION: Logout View ---
# Purpose: Log the user out and redirect to the login page.

@login_required
def logout_view(request):
    """
    Logs the current user out.
    Only accepts POST requests to prevent logout via a link (CSRF protection).
    """
    if request.method == 'POST':
        logout(request)
        messages.info(request, "You have been logged out successfully.")
    return redirect('accounts:login')


# --- SECTION: Profile View ---
# Purpose: Show the user's profile and let them edit their own information.

@login_required
def profile_view(request):
    """
    Handles viewing and editing the logged-in user's own profile.

    GET  → Show the profile form pre-filled with current info
    POST → Validate and save the updated profile info

    NOTE: Users can only edit their OWN profile — they cannot access others'.
          The request.user is always the currently logged-in user.
    """

    # The user editing their profile is always the one currently logged in
    # IMPORTANT: We never let users pass a user ID in the URL here
    #            (that would allow accessing another user's profile)
    user = request.user

    if request.method == 'POST':
        form = ProfileEditForm(request.POST, request.FILES, instance=user)

        if form.is_valid():
            form.save()
            messages.success(request, "Your profile has been updated successfully.")
            return redirect('accounts:profile')

    else:
        # Pre-fill the form with the current user's data
        form = ProfileEditForm(instance=user)

    return render(request, 'accounts/profile.html', {
        'form': form,
        'user_profile': user,
    })


# --- SECTION: Change Password (self-service) ---
# Purpose: Let the logged-in user change their own password.

@login_required
def change_password_view(request):
    if request.method == 'POST':
        form = StrongPasswordChangeForm(request.user, request.POST)
        if form.is_valid():
            user = form.save()
            # Keep the user logged in after password change
            update_session_auth_hash(request, user)
            messages.success(request, "Your password has been changed successfully.")
            return redirect('accounts:profile')
        else:
            messages.error(request, "Please correct the errors below.")
    else:
        form = StrongPasswordChangeForm(request.user)

    return render(request, 'accounts/change_password.html', {'form': form})


# --- SECTION: Admin — Reset User Password ---
# Purpose: Admin sets a new password for any user without needing the old one.

@admin_required
def admin_reset_password_view(request, user_id):
    target_user = get_object_or_404(CustomUser, id=user_id, is_approved=True)

    if request.method == 'POST':
        form = StrongSetPasswordForm(target_user, request.POST)
        if form.is_valid():
            form.save()
            name = target_user.get_full_name() or target_user.username
            messages.success(request, f"Password for {name} has been reset successfully.")
            return redirect('accounts:user_detail', user_id=user_id)
        else:
            messages.error(request, "Please correct the errors below.")
    else:
        form = StrongSetPasswordForm(target_user)

    return render(request, 'accounts/admin_reset_password.html', {
        'form': form,
        'target_user': target_user,
    })


# --- SECTION: Admin — Pending Approvals List ---
# Purpose: Show admins a list of users who have registered but not yet been approved.

@admin_required
def pending_approvals_view(request):
    """
    Admin-only view showing pending approvals and all approved users as tabs.
    """

    active_tab = request.GET.get('tab', 'pending')

    page_number = request.GET.get('page')
    role_filter = request.GET.get('role', '')

    # Pending tab dataset — only show users who have verified their email
    pending_users_qs = CustomUser.objects.filter(
        is_approved=False,
        is_active=False,
        email_verified=True,
    ).order_by('date_joined')

    # All users tab dataset
    all_users_qs = CustomUser.objects.filter(
        is_approved=True
    ).exclude(role=UserRole.ADMIN).order_by('last_name', 'first_name')

    if role_filter:
        all_users_qs = all_users_qs.filter(role=role_filter)

    if active_tab == 'all':
        all_paginator = Paginator(all_users_qs, 10)
        all_page_obj  = all_paginator.get_page(page_number)
        pending_page_obj = None
    else:
        pending_paginator = Paginator(pending_users_qs, 10)
        pending_page_obj  = pending_paginator.get_page(page_number)
        all_page_obj = None

    return render(request, 'accounts/pending_approvals.html', {
        'pending_users':    pending_page_obj,
        'page_obj':         pending_page_obj,
        'all_users':        all_page_obj,
        'all_page_obj':     all_page_obj,
        'active_tab':       active_tab,
        'role_filter':      role_filter,
        'pending_count':    pending_users_qs.count(),
        'role_choices':     [('HOMEOWNER', 'Homeowner'), ('TENANT', 'Tenant')],
    })


# --- SECTION: Admin — Approve User ---
# Purpose: Admin approves a pending user, making their account active.

@admin_required
def approve_user_view(request, user_id):
    """
    Admin approves a specific user account.
    Sets is_approved=True and is_active=True so they can log in.
    """

    if request.method == 'POST':
        # get_object_or_404 safely fetches the user, or shows a 404 if not found
        user_to_approve = get_object_or_404(CustomUser, id=user_id)

        # Activate the account
        user_to_approve.is_approved = True
        user_to_approve.is_active = True
        user_to_approve.save()
        notify_user(
            user_to_approve,
            "Account approved",
            "Your HOA Hub account has been approved. You can now log in.",
            reverse('accounts:login'),
        )

        messages.success(
            request,
            f"{user_to_approve.get_full_name() or user_to_approve.username}'s "
            f"account has been approved."
        )

    return redirect('accounts:pending_approvals')


# --- SECTION: Admin — Suspend User ---
# Purpose: Admin suspends an approved user, preventing login without deleting their account.

@admin_required
def suspend_user_view(request, user_id):
    if request.method == 'POST':
        user_to_suspend = get_object_or_404(CustomUser, id=user_id, is_approved=True)
        name = user_to_suspend.get_full_name() or user_to_suspend.username
        user_to_suspend.is_active = False
        user_to_suspend.save()
        messages.warning(request, f"{name}'s account has been suspended.")
    return redirect('accounts:pending_approvals')


# --- SECTION: Admin — Unsuspend User ---
# Purpose: Admin reactivates a previously suspended account.

@admin_required
def unsuspend_user_view(request, user_id):
    if request.method == 'POST':
        user_to_unsuspend = get_object_or_404(CustomUser, id=user_id, is_approved=True)
        name = user_to_unsuspend.get_full_name() or user_to_unsuspend.username
        user_to_unsuspend.is_active = True
        user_to_unsuspend.save()
        messages.success(request, f"{name}'s account has been reactivated.")
    return redirect('accounts:pending_approvals')


# --- SECTION: Admin — User Detail ---
# Purpose: Show admin a read-only profile page for any approved user.

@admin_required
def user_detail_view(request, user_id):
    target_user = get_object_or_404(
        CustomUser,
        id=user_id,
        is_approved=True,
    )
    return render(request, 'accounts/user_detail.html', {'target_user': target_user})


# --- SECTION: Admin — Reject User ---
# Purpose: Admin rejects and deletes a pending user's registration.

@admin_required
def reject_user_view(request, user_id):
    """
    Admin rejects and permanently deletes a pending user account.
    This is used when a registration is fraudulent or doesn't belong to the HOA.
    """

    if request.method == 'POST':
        user_to_reject = get_object_or_404(CustomUser, id=user_id)
        username = user_to_reject.get_full_name() or user_to_reject.username

        # Only allow rejecting accounts that are still pending
        if not user_to_reject.is_approved:
            user_to_reject.delete()
            messages.warning(request, f"{username}'s registration has been rejected and removed.")
        else:
            messages.error(request, "Cannot reject an already approved account.")

    return redirect('accounts:pending_approvals')
