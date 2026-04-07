"""
FILE: dashboard/views.py
WHAT IT IS: View functions for the dashboard app
WHAT IT DOES: Handles the main landing page and role-based dashboard routing
WHY IT EXISTS: After login, users need to be sent to the right dashboard for their role

Role logic:
  - ADMIN role        → sees admin dashboard with approvals count and quick links
  - HOMEOWNER/TENANT  → sees member dashboard with personal info and announcements
"""

from django.shortcuts import render, redirect
from django.contrib.auth.decorators import login_required
from accounts.models import CustomUser, UserRole


# --- SECTION: Root Redirect ---
# Purpose: Redirect the root URL (/) to the dashboard home.

def index_redirect(request):
    """Redirect the root URL to the dashboard home."""
    return redirect('dashboard:home')


# --- SECTION: Dashboard Home ---
# Purpose: Show the correct dashboard based on the user's role.

@login_required
def dashboard_home(request):
    """
    The main dashboard view. Checks the user's role and renders
    the appropriate template.

    Admin      → admin_dashboard.html (system overview, pending approvals)
    Homeowner/
    Tenant     → member_dashboard.html (personal info, announcements)
    """
    user = request.user

    if user.role == UserRole.ADMIN:
        # Count pending user approvals to show in the admin dashboard badge
        pending_count = CustomUser.objects.filter(
            is_approved=False,
            is_active=False
        ).count()

        return render(request, 'dashboard/admin_dashboard.html', {
            'pending_count': pending_count,
        })

    else:
        # Member dashboard — show the logged-in user's own info
        return render(request, 'dashboard/member_dashboard.html', {})
