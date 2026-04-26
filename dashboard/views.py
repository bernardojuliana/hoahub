"""
FILE: dashboard/views.py
WHAT IT IS: View functions for the dashboard and reports
WHAT IT DOES: Handles role-based dashboards and admin CSV report exports
WHY IT EXISTS: After login, users are routed to their dashboard.
               Admins also get access to system-wide reports.

Views defined here:
  index_redirect         â†’ redirects / to /dashboard/home/
  dashboard_home         â†’ shows admin or member dashboard based on role
  reports_home           â†’ admin: reports overview page with filters
  export_payments_csv    â†’ admin: downloads payment summary as CSV
  export_assets_csv      â†’ admin: downloads asset usage as CSV
  export_bookings_csv    â†’ admin: downloads booking history as CSV
"""

import csv
import json
from datetime import date
from django.shortcuts import render, redirect
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.utils import timezone

from accounts.models import CustomUser, UserRole
from payments.models import Due, Payment, PaymentStatus
from assets.models import Asset, BorrowRequest, BorrowStatus
from bookings.models import Booking, BookingStatus


# --- SECTION: Helper â€” Admin Access Check ---

def admin_required(view_func):
    """Decorator to restrict a view to ADMIN role users only."""
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('accounts:login')
        if request.user.role != UserRole.ADMIN:
            from django.contrib import messages
            messages.error(request, "You do not have permission to access that page.")
            return redirect('dashboard:home')
        return view_func(request, *args, **kwargs)
    wrapper.__name__ = view_func.__name__
    return wrapper


# --- SECTION: Root Redirect ---

def index_redirect(request):
    """Redirect the root URL to the dashboard home."""
    return redirect('dashboard:home')


# --- SECTION: Dashboard Home ---
# Purpose: Show the correct dashboard based on the user's role.

@login_required
def dashboard_home(request):
    """
    Routes to admin or member dashboard based on the user's role.
    Admin sees system overview with real counts.
    Members see their personal info and status.
    """
    user = request.user

    if user.role == UserRole.ADMIN:
        from community.models import Complaint, ComplaintStatus, Announcement
        from django.db.models import Sum

        # Stat cards
        pending_approvals = CustomUser.objects.filter(is_approved=False, is_active=False).count()
        pending_payments  = Payment.objects.filter(status=PaymentStatus.PENDING).count()
        pending_bookings  = Booking.objects.filter(status=BookingStatus.PENDING).count()
        open_complaints   = Complaint.objects.exclude(status=ComplaintStatus.RESOLVED).count()

        # Monthly payment chart — last 6 months of verified payments
        MONTH_ABBR = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec']
        today = date.today()
        chart_labels = []
        chart_data = []
        for i in range(5, -1, -1):
            m = today.month - i
            y = today.year
            while m <= 0:
                m += 12
                y -= 1
            total = Payment.objects.filter(
                status=PaymentStatus.VERIFIED,
                date_submitted__year=y,
                date_submitted__month=m,
            ).aggregate(t=Sum('amount_paid'))['t'] or 0
            chart_labels.append(f"{MONTH_ABBR[m - 1]} {y}")
            chart_data.append(float(total))

        # Recent announcements (last 5)
        recent_announcements = Announcement.objects.order_by('-date_created')[:5]

        # Calendar events: approved (blue) + pending (orange) bookings
        _SLOT_TIMES = {
            'MORNING':   ('06:00:00', '12:00:00'),
            'AFTERNOON': ('12:00:00', '18:00:00'),
            'EVENING':   ('18:00:00', '22:00:00'),
            'FULL_DAY':  ('06:00:00', '22:00:00'),
        }
        calendar_events = []
        all_bookings = Booking.objects.filter(
            status__in=[BookingStatus.APPROVED, BookingStatus.PENDING]
        ).select_related('member', 'amenity')
        for b in all_bookings:
            start_t, end_t = _SLOT_TIMES.get(b.time_slot, ('06:00:00', '22:00:00'))
            name = b.member.get_full_name() or b.member.username
            calendar_events.append({
                'title': f"{b.amenity.name} – {name}",
                'start': f"{b.booking_date}T{start_t}",
                'end':   f"{b.booking_date}T{end_t}",
                'color': '#0d6efd' if b.status == BookingStatus.APPROVED else '#fd7e14',
                'extendedProps': {
                    'status':    b.status,
                    'type':      'booking',
                    'amenity':   b.amenity.name,
                    'member':    name,
                    'date':      b.booking_date.strftime('%B %d, %Y'),
                    'slot':      b.get_time_slot_display(),
                    'purpose':   b.purpose,
                    'guests':    b.number_of_guests,
                    'remarks':   b.admin_remarks or '',
                },
            })

        return render(request, 'dashboard/admin_dashboard.html', {
            'pending_count':        pending_approvals,
            'pending_payments':     pending_payments,
            'pending_bookings':     pending_bookings,
            'open_complaints':      open_complaints,
            'chart_labels':         json.dumps(chart_labels),
            'chart_data':           json.dumps(chart_data),
            'recent_announcements': recent_announcements,
            'calendar_events':      json.dumps(calendar_events),
        })

    else:
        # Member dashboard â€” show their own unpaid dues and active bookings
        from payments.models import Due

        unpaid_dues_count = Due.objects.filter(member=user, is_paid=False).count()
        active_bookings   = Booking.objects.filter(
            member=user,
            status=BookingStatus.APPROVED
        ).count()
        is_delinquent     = Due.objects.filter(member=user, is_paid=False).exists() and \
                            any(d.is_overdue() for d in Due.objects.filter(member=user, is_paid=False))

        # Calendar events: member's bookings (green) + due dates (red/yellow)
        _SLOT_TIMES = {
            'MORNING':   ('06:00:00', '12:00:00'),
            'AFTERNOON': ('12:00:00', '18:00:00'),
            'EVENING':   ('18:00:00', '22:00:00'),
            'FULL_DAY':  ('06:00:00', '22:00:00'),
        }
        calendar_events = []
        member_bookings = Booking.objects.filter(
            member=user,
            status=BookingStatus.APPROVED
        ).select_related('amenity')
        for b in member_bookings:
            start_t, end_t = _SLOT_TIMES.get(b.time_slot, ('06:00:00', '22:00:00'))
            calendar_events.append({
                'title': b.amenity.name,
                'start': f"{b.booking_date}T{start_t}",
                'end':   f"{b.booking_date}T{end_t}",
                'color': '#198754',
                'extendedProps': {
                    'type':    'booking',
                    'amenity': b.amenity.name,
                    'date':    b.booking_date.strftime('%B %d, %Y'),
                    'slot':    b.get_time_slot_display(),
                    'purpose': b.purpose,
                    'guests':  b.number_of_guests,
                    'status':  b.status,
                    'url':     '',
                },
            })
        for d in Due.objects.filter(member=user, is_paid=False):
            overdue = d.is_overdue()
            calendar_events.append({
                'title':     f"Due: {d.get_due_type_display()}",
                'start':     str(d.due_date),
                'allDay':    True,
                'color':     '#dc3545' if overdue else '#ffc107',
                'textColor': '#ffffff' if overdue else '#212529',
                'extendedProps': {
                    'type':        'due',
                    'due_type':    d.get_due_type_display(),
                    'amount':      str(d.amount),
                    'due_date':    d.due_date.strftime('%B %d, %Y'),
                    'description': d.description or '',
                    'overdue':     overdue,
                },
            })

        return render(request, 'dashboard/member_dashboard.html', {
            'unpaid_dues_count':  unpaid_dues_count,
            'active_bookings':    active_bookings,
            'is_delinquent':      is_delinquent,
            'calendar_events':    json.dumps(calendar_events),
        })


# ============================================================
# PHASE 9 â€” REPORTS (Admin only)
# ============================================================

# --- SECTION: Reports Home ---
# Purpose: Admin sees an overview of all reports with filter options.

@admin_required
def reports_home(request):
    """
    Shows the admin a reports overview page.
    Filters: month and year for payment reports.
    """
    from django.db.models import Sum, Count

    # Get filter params from URL query string
    month = request.GET.get('month', '')
    year  = request.GET.get('year', str(timezone.now().year))

    # --- Payment Summary ---
    payments_qs = Payment.objects.filter(status=PaymentStatus.VERIFIED)
    if month:
        payments_qs = payments_qs.filter(date_submitted__month=month)
    if year:
        payments_qs = payments_qs.filter(date_submitted__year=year)

    total_collected = payments_qs.aggregate(total=Sum('amount_paid'))['total'] or 0
    payment_count   = payments_qs.count()

    # --- Unpaid / Delinquent count ---
    overdue_dues = [d for d in Due.objects.filter(is_paid=False) if d.is_overdue()]

    # --- Asset Usage ---
    total_assets      = Asset.objects.count()
    borrowed_assets   = BorrowRequest.objects.filter(status=BorrowStatus.APPROVED).count()
    damage_reports    = BorrowRequest.objects.filter(
        damage_report__isnull=False
    ).count()

    # --- Booking Summary ---
    approved_bookings = Booking.objects.filter(status=BookingStatus.APPROVED).count()
    total_bookings    = Booking.objects.count()

    # Build month/year choices for filter dropdowns
    months = [
        (1,'January'),(2,'February'),(3,'March'),(4,'April'),
        (5,'May'),(6,'June'),(7,'July'),(8,'August'),
        (9,'September'),(10,'October'),(11,'November'),(12,'December'),
    ]
    current_year = timezone.now().year
    years = list(range(current_year - 3, current_year + 1))

    return render(request, 'dashboard/reports.html', {
        'total_collected':  total_collected,
        'payment_count':    payment_count,
        'overdue_count':    len(overdue_dues),
        'total_assets':     total_assets,
        'borrowed_assets':  borrowed_assets,
        'damage_reports':   damage_reports,
        'approved_bookings':approved_bookings,
        'total_bookings':   total_bookings,
        'months':           months,
        'years':            years,
        'selected_month':   month,
        'selected_year':    year,
    })


# --- SECTION: Export Payments CSV ---
# Purpose: Admin downloads a CSV of all verified payments.

@admin_required
def export_payments_csv(request):
    """
    Exports payment data as a CSV file.
    Admin can filter by month and year via query string.
    Uses Python's built-in csv module â€” no extra packages needed.
    """
    month = request.GET.get('month', '')
    year  = request.GET.get('year', '')

    # Build the filename dynamically
    filename = f"payments_report"
    if year:
        filename += f"_{year}"
    if month:
        filename += f"_{month.zfill(2)}"
    filename += ".csv"

    # Set up the HTTP response as a CSV file download
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'

    writer = csv.writer(response)

    # Write the header row
    writer.writerow([
        'Member', 'Due Type', 'Amount Due', 'Amount Paid',
        'Reference #', 'Status', 'Date Submitted', 'Date Reviewed', 'Admin Remarks'
    ])

    # Build the queryset
    payments = Payment.objects.select_related('member', 'due').order_by('-date_submitted')
    if month:
        payments = payments.filter(date_submitted__month=month)
    if year:
        payments = payments.filter(date_submitted__year=year)

    # Write each payment as a row
    for payment in payments:
        writer.writerow([
            payment.member.get_full_name() or payment.member.username,
            payment.due.get_due_type_display(),
            payment.due.amount,
            payment.amount_paid,
            payment.reference_number or '',
            payment.get_status_display(),
            payment.date_submitted.strftime('%Y-%m-%d') if payment.date_submitted else '',
            payment.date_reviewed.strftime('%Y-%m-%d') if payment.date_reviewed else '',
            payment.admin_remarks or '',
        ])

    return response


# --- SECTION: Export Assets CSV ---

@admin_required
def export_assets_csv(request):
    """Exports asset inventory and borrow history as a CSV file."""
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="assets_report.csv"'

    writer = csv.writer(response)
    writer.writerow([
        'Asset Name', 'Category', 'Total Qty', 'Available Qty',
        'Condition', 'Status',
        'Times Borrowed', 'Damage Reports'
    ])

    assets = Asset.objects.all()

    for asset in assets:
        times_borrowed  = BorrowRequest.objects.filter(asset=asset, status=BorrowStatus.RETURNED).count()
        damage_count    = BorrowRequest.objects.filter(
            asset=asset, damage_report__isnull=False
        ).count()

        writer.writerow([
            asset.name,
            asset.get_category_display(),
            asset.quantity,
            asset.quantity_available,
            asset.condition or '',
            asset.get_status_display(),
            times_borrowed,
            damage_count,
        ])

    return response


# --- SECTION: Export Bookings CSV ---

@login_required
def tutorial(request):
    """Renders the grouped Help & Tutorial page for all authenticated users."""
    return render(request, 'dashboard/tutorial.html')


@admin_required
def export_bookings_csv(request):
    """Exports booking history as a CSV file."""
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="bookings_report.csv"'

    writer = csv.writer(response)
    writer.writerow([
        'Member', 'Amenity', 'Date', 'Time Slot',
        'Guests', 'Purpose', 'Status', 'Date Requested'
    ])

    bookings = Booking.objects.select_related('member', 'amenity').order_by('-booking_date')

    for booking in bookings:
        writer.writerow([
            booking.member.get_full_name() or booking.member.username,
            booking.amenity.name,
            booking.booking_date.strftime('%Y-%m-%d'),
            booking.get_time_slot_display(),
            booking.number_of_guests,
            booking.purpose,
            booking.get_status_display(),
            booking.date_requested.strftime('%Y-%m-%d') if booking.date_requested else '',
        ])

    return response
