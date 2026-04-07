"""
FILE: dashboard/views.py
WHAT IT IS: View functions for the dashboard app
WHAT IT DOES: Handles the main landing page and role-based dashboard routing
WHY IT EXISTS: After login, users need to be sent to the right dashboard for their role

Role logic:
  - Admin role   → sees admin dashboard with approvals, payments, bookings overview
  - Homeowner/Tenant → sees member dashboard with personal info and announcements
"""

from django.shortcuts import render, redirect
from django.contrib.auth.decorators import login_required


# --- SECTION: Root Redirect ---
# Purpose: Redirect the root URL (/) to the appropriate dashboard

def index_redirect(request):
    """
    Redirect the root URL to the dashboard home.
    If not logged in, Django's @login_required will send them to the login page.
    """
    return redirect('dashboard:home')


# --- SECTION: Dashboard Home ---
# Purpose: Show the correct dashboard based on the user's role

@login_required
def dashboard_home(request):
    """
    The main dashboard view. Checks the user's role and renders
    the appropriate template.

    - Admin users get the admin dashboard (overview of system activity)
    - Homeowner and Tenant users get the member dashboard (their personal info)
    """
    user = request.user

    # Check if user is an admin (role will be set up in Phase 2)
    # For now, we use a placeholder — full role logic added in Phase 2
    if hasattr(user, 'role') and user.role == 'ADMIN':
        return render(request, 'dashboard/admin_dashboard.html', {
            'user': user,
        })
    else:
        return render(request, 'dashboard/member_dashboard.html', {
            'user': user,
        })
