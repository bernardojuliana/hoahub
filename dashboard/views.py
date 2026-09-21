"""
FILE: dashboard/views.py
WHAT IT IS: View functions for the dashboard and reports
WHAT IT DOES:
- Admin dashboard
- Member dashboard
- Calendar events
- Reports
- CSV exports
"""

import csv
import json

from datetime import date

from django.shortcuts import render, redirect
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.utils import timezone
from django.db.models import Q

from accounts.models import CustomUser, UserRole
from payments.models import Due, Payment, PaymentStatus
from assets.models import Asset, BorrowRequest, BorrowStatus
from bookings.models import Booking, BookingStatus


# ============================================================
# ADMIN ACCESS DECORATOR
# ============================================================

def admin_required(view_func):

    def wrapper(request, *args, **kwargs):

        if not request.user.is_authenticated:
            return redirect('accounts:login')

        if request.user.role != UserRole.ADMIN:

            from django.contrib import messages

            messages.error(
                request,
                "You do not have permission to access that page."
            )

            return redirect('dashboard:home')

        return view_func(
            request,
            *args,
            **kwargs
        )

    wrapper.__name__ = view_func.__name__

    return wrapper


# ============================================================
# ROOT REDIRECT
# ============================================================

def index_redirect(request):

    return redirect(
        'dashboard:home'
    )


# ============================================================
# DASHBOARD HOME
# ============================================================

@login_required
def dashboard_home(request):

    user = request.user


    # ========================================================
    # ADMIN DASHBOARD
    # ========================================================

    if user.role == UserRole.ADMIN:

        from community.models import (
            Complaint,
            ComplaintStatus,
            Announcement,
        )

        from django.db.models import Sum


        # ----------------------------------------------------
        # STAT CARDS
        # ----------------------------------------------------

        pending_approvals = (
            CustomUser.objects.filter(
                is_approved=False,
                is_active=False,
                email_verified=True,
            ).count()
        )


        pending_payments = (
            Payment.objects.filter(
                status=PaymentStatus.PENDING
            ).count()
        )


        pending_bookings = (
            Booking.objects.filter(
                status=BookingStatus.PENDING
            ).count()
        )


        open_complaints = (
            Complaint.objects.exclude(
                status=ComplaintStatus.RESOLVED
            ).count()
        )


        # ----------------------------------------------------
        # PAYMENT CHART
        # ----------------------------------------------------

        MONTH_ABBR = [
            'Jan',
            'Feb',
            'Mar',
            'Apr',
            'May',
            'Jun',
            'Jul',
            'Aug',
            'Sep',
            'Oct',
            'Nov',
            'Dec',
        ]


        today = date.today()

        chart_labels = []
        chart_data = []


        for i in range(5, -1, -1):

            month = today.month - i
            year = today.year


            while month <= 0:

                month += 12
                year -= 1


            total = (
                Payment.objects
                .filter(
                    status=PaymentStatus.VERIFIED,
                    date_submitted__year=year,
                    date_submitted__month=month,
                )
                .aggregate(
                    total=Sum('amount_paid')
                )['total']
                or 0
            )


            chart_labels.append(
                f"{MONTH_ABBR[month - 1]} {year}"
            )

            chart_data.append(
                float(total)
            )


        # ----------------------------------------------------
        # ANNOUNCEMENTS
        # ----------------------------------------------------

        recent_announcements = (
            Announcement.objects
            .order_by('-date_created')[:5]
        )


        # ====================================================
        # ADMIN BOOKING CALENDAR
        # ====================================================

        calendar_events = []


        all_bookings = (
            Booking.objects
            .filter(
                status__in=[
                    BookingStatus.APPROVED,
                    BookingStatus.PENDING,
                ]
            )
            .select_related(
                'member',
                'amenity',
            )
            .order_by(
                'booking_date',
                'start_time',
            )
        )


        for booking in all_bookings:

            member_name = (
                booking.member.get_full_name()
                or booking.member.username
            )


            # ------------------------------------------------
            # EXACT BOOKED TIME
            # ------------------------------------------------

            if (
                booking.start_time
                and booking.end_time
            ):

                exact_time = (
                    booking.start_time.strftime(
                        '%I:%M %p'
                    )
                    +
                    ' - '
                    +
                    booking.end_time.strftime(
                        '%I:%M %p'
                    )
                )

            else:

                exact_time = (
                    'Not specified'
                )


            # ------------------------------------------------
            # EVENT START
            # ------------------------------------------------

            if booking.start_time:

                event_start = (
                    booking.booking_date.isoformat()
                    +
                    'T'
                    +
                    booking.start_time.strftime(
                        '%H:%M:%S'
                    )
                )

                is_all_day = False

            else:

                event_start = (
                    booking.booking_date.isoformat()
                )

                is_all_day = True


            # ------------------------------------------------
            # EVENT END
            # ------------------------------------------------

            event_end = None


            if booking.end_time:

                event_end = (
                    booking.booking_date.isoformat()
                    +
                    'T'
                    +
                    booking.end_time.strftime(
                        '%H:%M:%S'
                    )
                )


            # ------------------------------------------------
            # EVENT OBJECT
            # ------------------------------------------------

            event = {

                'id': booking.id,

                'title': (
                    f"{booking.amenity.name} – "
                    f"{member_name}"
                ),

                'start': event_start,

                'allDay': is_all_day,

                'backgroundColor': (
                    '#0d6efd'
                    if booking.status == BookingStatus.APPROVED
                    else '#fd7e14'
                ),

                'borderColor': (
                    '#0d6efd'
                    if booking.status == BookingStatus.APPROVED
                    else '#fd7e14'
                ),

                'textColor': '#ffffff',

                'extendedProps': {

                    'booking_id':
                        booking.id,

                    'type':
                        'booking',

                    'status':
                        booking.status,

                    'amenity':
                        booking.amenity.name,

                    'member':
                        member_name,

                    'date':
                        booking.booking_date.strftime(
                            '%B %d, %Y'
                        ),

                    # Exact time from database
                    'exact_time':
                        exact_time,

                    # Backward-compatible value
                    'slot':
                        exact_time,

                    'purpose':
                        booking.purpose
                        or 'N/A',

                    'guests':
                        (
                            booking.number_of_guests
                            if booking.number_of_guests is not None
                            else 0
                        ),

                    'remarks':
                        booking.admin_remarks
                        or '',
                },
            }


            if event_end:

                event['end'] = (
                    event_end
                )


            calendar_events.append(
                event
            )


        # ----------------------------------------------------
        # ADMIN RENDER
        # ----------------------------------------------------

        return render(
            request,
            'dashboard/admin_dashboard.html',
            {

                'pending_count':
                    pending_approvals,

                'pending_payments':
                    pending_payments,

                'pending_bookings':
                    pending_bookings,

                'open_complaints':
                    open_complaints,

                'chart_labels':
                    json.dumps(
                        chart_labels
                    ),

                'chart_data':
                    json.dumps(
                        chart_data
                    ),

                'recent_announcements':
                    recent_announcements,

                'calendar_events':
                    json.dumps(
                        calendar_events
                    ),
            }
        )


    # ========================================================
    # MEMBER DASHBOARD
    # ========================================================

    else:

        # ----------------------------------------------------
        # CURRENT LOCAL DATE AND TIME
        # ----------------------------------------------------

        now = timezone.localtime()

        today = now.date()

        current_time = now.time()


        # ----------------------------------------------------
        # UNPAID DUES
        # ----------------------------------------------------

        unpaid_dues = (
            Due.objects.filter(
                member=user,
                is_paid=False,
            )
        )


        unpaid_dues_count = (
            unpaid_dues.count()
        )


        # ----------------------------------------------------
        # DELINQUENCY
        # ----------------------------------------------------

        is_delinquent = (

            unpaid_dues.exists()

            and any(

                due.is_overdue()

                for due in unpaid_dues

            )

        )


        # ====================================================
        # ACTIVE BOOKINGS
        #
        # Active only if:
        #
        # 1. Status is APPROVED
        #
        # AND
        #
        # 2. Date is in the future
        #
        # OR
        #
        # 3. Booking is today and END TIME
        #    has not passed yet.
        # ====================================================

        active_bookings = (

            Booking.objects

            .filter(
                member=user,
                status=BookingStatus.APPROVED,
            )

            .filter(

                Q(
                    booking_date__gt=today
                )

                |

                Q(
                    booking_date=today,
                    end_time__gt=current_time,
                )

            )

            .count()

        )


        # ====================================================
        # MEMBER CALENDAR
        # ====================================================

        calendar_events = []


        member_bookings = (

            Booking.objects

            .filter(
                member=user,
                status=BookingStatus.APPROVED,
            )

            .select_related(
                'amenity'
            )

            .order_by(
                'booking_date',
                'start_time',
            )

        )


        for booking in member_bookings:


            # ------------------------------------------------
            # EXACT BOOKING TIME
            # ------------------------------------------------

            if (
                booking.start_time
                and booking.end_time
            ):

                exact_time = (

                    booking.start_time.strftime(
                        '%I:%M %p'
                    )

                    +

                    ' - '

                    +

                    booking.end_time.strftime(
                        '%I:%M %p'
                    )

                )

            else:

                exact_time = (
                    'Not specified'
                )


            # ------------------------------------------------
            # CALENDAR START
            # ------------------------------------------------

            if booking.start_time:

                event_start = (

                    booking.booking_date.isoformat()

                    +

                    'T'

                    +

                    booking.start_time.strftime(
                        '%H:%M:%S'
                    )

                )

                is_all_day = False

            else:

                event_start = (
                    booking.booking_date.isoformat()
                )

                is_all_day = True


            # ------------------------------------------------
            # CALENDAR END
            # ------------------------------------------------

            event_end = None


            if booking.end_time:

                event_end = (

                    booking.booking_date.isoformat()

                    +

                    'T'

                    +

                    booking.end_time.strftime(
                        '%H:%M:%S'
                    )

                )


            # ------------------------------------------------
            # MEMBER BOOKING EVENT
            # ------------------------------------------------

            event = {

                'id':
                    booking.id,

                'title':
                    booking.amenity.name,

                'start':
                    event_start,

                'allDay':
                    is_all_day,

                'color':
                    '#198754',

                'extendedProps': {

                    'booking_id':
                        booking.id,

                    'type':
                        'booking',

                    'amenity':
                        booking.amenity.name,

                    'date':
                        booking.booking_date.strftime(
                            '%B %d, %Y'
                        ),

                    'exact_time':
                        exact_time,

                    'slot':
                        exact_time,

                    'purpose':
                        booking.purpose
                        or 'N/A',

                    'guests':
                        (
                            booking.number_of_guests
                            if booking.number_of_guests is not None
                            else 0
                        ),

                    'status':
                        booking.status,

                    'url':
                        '',
                },

            }


            if event_end:

                event['end'] = (
                    event_end
                )


            calendar_events.append(
                event
            )


        # ====================================================
        # MEMBER DUE CALENDAR
        # ====================================================

        for due in unpaid_dues:

            overdue = (
                due.is_overdue()
            )


            calendar_events.append({

                'title':
                    f"Due: "
                    f"{due.get_due_type_display()}",

                'start':
                    str(
                        due.due_date
                    ),

                'allDay':
                    True,

                'color':
                    (
                        '#dc3545'
                        if overdue
                        else '#ffc107'
                    ),

                'textColor':
                    (
                        '#ffffff'
                        if overdue
                        else '#212529'
                    ),

                'extendedProps': {

                    'type':
                        'due',

                    'due_type':
                        due.get_due_type_display(),

                    'amount':
                        str(
                            due.amount
                        ),

                    'due_date':
                        due.due_date.strftime(
                            '%B %d, %Y'
                        ),

                    'description':
                        due.description
                        or '',

                    'overdue':
                        overdue,
                },

            })


        # ----------------------------------------------------
        # MEMBER RENDER
        # ----------------------------------------------------

        return render(
            request,
            'dashboard/member_dashboard.html',
            {

                'unpaid_dues_count':
                    unpaid_dues_count,

                'active_bookings':
                    active_bookings,

                'is_delinquent':
                    is_delinquent,

                'calendar_events':
                    json.dumps(
                        calendar_events
                    ),

            }
        )


# ============================================================
# REPORTS HOME
# ============================================================

@admin_required
def reports_home(request):

    from django.db.models import Sum


    month = request.GET.get(
        'month',
        ''
    )


    year = request.GET.get(
        'year',
        str(
            timezone.now().year
        )
    )


    # --------------------------------------------------------
    # PAYMENT SUMMARY
    # --------------------------------------------------------

    payments_qs = (
        Payment.objects.filter(
            status=PaymentStatus.VERIFIED
        )
    )


    if month:

        payments_qs = (
            payments_qs.filter(
                date_submitted__month=month
            )
        )


    if year:

        payments_qs = (
            payments_qs.filter(
                date_submitted__year=year
            )
        )


    total_collected = (

        payments_qs.aggregate(
            total=Sum(
                'amount_paid'
            )
        )['total']

        or 0

    )


    payment_count = (
        payments_qs.count()
    )


    # --------------------------------------------------------
    # OVERDUE
    # --------------------------------------------------------

    overdue_dues = [

        due

        for due in Due.objects.filter(
            is_paid=False
        )

        if due.is_overdue()

    ]


    # --------------------------------------------------------
    # ASSETS
    # --------------------------------------------------------

    total_assets = (
        Asset.objects.count()
    )


    borrowed_assets = (

        BorrowRequest.objects.filter(
            status=BorrowStatus.APPROVED
        ).count()

    )


    damage_reports = (

        BorrowRequest.objects.filter(
            damage_report__isnull=False
        ).count()

    )


    # --------------------------------------------------------
    # BOOKINGS
    # --------------------------------------------------------

    approved_bookings = (

        Booking.objects.filter(
            status=BookingStatus.APPROVED
        ).count()

    )


    total_bookings = (
        Booking.objects.count()
    )


    # --------------------------------------------------------
    # MONTHS
    # --------------------------------------------------------

    months = [

        (1, 'January'),
        (2, 'February'),
        (3, 'March'),
        (4, 'April'),
        (5, 'May'),
        (6, 'June'),
        (7, 'July'),
        (8, 'August'),
        (9, 'September'),
        (10, 'October'),
        (11, 'November'),
        (12, 'December'),

    ]


    current_year = (
        timezone.now().year
    )


    years = list(
        range(
            current_year - 3,
            current_year + 1
        )
    )


    return render(
        request,
        'dashboard/reports.html',
        {

            'total_collected':
                total_collected,

            'payment_count':
                payment_count,

            'overdue_count':
                len(
                    overdue_dues
                ),

            'total_assets':
                total_assets,

            'borrowed_assets':
                borrowed_assets,

            'damage_reports':
                damage_reports,

            'approved_bookings':
                approved_bookings,

            'total_bookings':
                total_bookings,

            'months':
                months,

            'years':
                years,

            'selected_month':
                month,

            'selected_year':
                year,

        }
    )


# ============================================================
# EXPORT PAYMENTS CSV
# ============================================================

@admin_required
def export_payments_csv(request):

    month = request.GET.get('month', '')
    year = request.GET.get('year', '')

    filename = 'payments_report'

    if year:
        filename += f"_{year}"

    if month:
        filename += f"_{month.zfill(2)}"

    filename += '.csv'

    response = HttpResponse(
        content_type='text/csv'
    )

    response['Content-Disposition'] = (
        f'attachment; filename="{filename}"'
    )

    writer = csv.writer(response)

    writer.writerow([
        'Member',
        'Due Type',
        'Amount Due',
        'Amount Paid',
        'Reference #',
        'Status',
        'Date Submitted',
        'Date Reviewed',
        'Admin Remarks',
        'Refund Status',
        'Refund Method',
        'Refund Reference',
        'Refund Date',
        'Refund Remarks',
    ])

    payments = (
        Payment.objects
        .select_related(
            'member',
            'due'
        )
        .order_by(
            '-date_submitted'
        )
    )

    if month:
        payments = payments.filter(
            date_submitted__month=month
        )

    if year:
        payments = payments.filter(
            date_submitted__year=year
        )

    for payment in payments:

        refund_status = ''
        refund_method = ''
        refund_reference = ''
        refund_date = ''
        refund_remarks = ''

        # =====================================================
        # CHECK ASSET SECURITY DEPOSIT REFUND
        # =====================================================

        asset_request = (
            BorrowRequest.objects
            .filter(
                member=payment.member,
                fee_type='SECURITY_DEPOSIT',
                fee_amount=payment.amount_paid,
            )
            .order_by('-id')
            .first()
        )

        if asset_request and asset_request.deposit_returned_at:

            refund_status = 'Refunded'
            refund_method = (
                asset_request.deposit_return_method
                or ''
            )
            refund_reference = (
                asset_request.deposit_return_reference
                or ''
            )
            refund_date = (
                asset_request.deposit_returned_at.strftime(
                    '%Y-%m-%d'
                )
            )
            refund_remarks = (
                asset_request.deposit_return_remarks
                or ''
            )

        # =====================================================
        # CHECK AMENITY BOOKING DEPOSIT REFUND
        # =====================================================

        if not refund_status:

            booking = (
                Booking.objects
                .filter(
                    member=payment.member,
                    total_fee=payment.amount_paid,
                    deposit_status='RETURNED',
                )
                .order_by('-id')
                .first()
            )

            if booking and booking.deposit_returned_at:

                refund_status = 'Refunded'
                refund_method = (
                    booking.deposit_return_method
                    or ''
                )
                refund_reference = (
                    booking.deposit_return_reference
                    or ''
                )
                refund_date = (
                    booking.deposit_returned_at.strftime(
                        '%Y-%m-%d'
                    )
                )
                refund_remarks = (
                    booking.deposit_return_remarks
                    or ''
                )

        writer.writerow([
            (
                payment.member.get_full_name()
                or payment.member.username
            ),

            payment.due.get_due_type_display(),

            payment.due.amount,

            payment.amount_paid,

            payment.reference_number
            or '',

            payment.get_status_display(),

            (
                payment.date_submitted.strftime(
                    '%Y-%m-%d'
                )
                if payment.date_submitted
                else ''
            ),

            (
                payment.date_reviewed.strftime(
                    '%Y-%m-%d'
                )
                if payment.date_reviewed
                else ''
            ),

            payment.admin_remarks
            or '',

            refund_status,
            refund_method,
            refund_reference,
            refund_date,
            refund_remarks,
        ])

    return response

# ============================================================
# EXPORT ASSETS CSV
# ============================================================

@admin_required
def export_assets_csv(request):

    response = HttpResponse(
        content_type='text/csv'
    )


    response[
        'Content-Disposition'
    ] = (
        'attachment; '
        'filename="assets_report.csv"'
    )


    writer = csv.writer(
        response
    )


    writer.writerow([

        'Asset Name',

        'Category',

        'Total Qty',

        'Available Qty',

        'Condition',

        'Status',

        'Times Borrowed',

        'Damage Reports',

    ])


    assets = (
        Asset.objects.all()
    )


    for asset in assets:

        times_borrowed = (

            BorrowRequest.objects.filter(

                asset=asset,

                status=BorrowStatus.RETURNED,

            ).count()

        )


        damage_count = (

            BorrowRequest.objects.filter(

                asset=asset,

                damage_report__isnull=False,

            ).count()

        )


        writer.writerow([

            asset.name,

            asset.get_category_display(),

            asset.quantity,

            asset.quantity_available,

            asset.condition
            or '',

            asset.get_status_display(),

            times_borrowed,

            damage_count,

        ])


    return response


# ============================================================
# TUTORIAL
# ============================================================

@login_required
def tutorial(request):

    return render(
        request,
        'dashboard/tutorial.html'
    )


# ============================================================
# EXPORT BOOKINGS CSV
# ============================================================

@admin_required
def export_bookings_csv(request):

    response = HttpResponse(
        content_type='text/csv'
    )


    response[
        'Content-Disposition'
    ] = (
        'attachment; '
        'filename="bookings_report.csv"'
    )


    writer = csv.writer(
        response
    )


    writer.writerow([

        'Member',

        'Amenity',

        'Date',

        'Time',

        'Guests',

        'Purpose',

        'Status',

        'Date Requested',

    ])


    bookings = (

        Booking.objects

        .select_related(
            'member',
            'amenity'
        )

        .order_by(
            '-booking_date'
        )

    )


    for booking in bookings:

        writer.writerow([

            (
                booking.member.get_full_name()
                or booking.member.username
            ),

            booking.amenity.name,

            booking.booking_date.strftime(
                '%Y-%m-%d'
            ),

            # Exact start/end booking time
            booking.time_range_display(),

            booking.number_of_guests,

            booking.purpose,

            booking.get_status_display(),

            (
                booking.date_requested.strftime(
                    '%Y-%m-%d'
                )
                if booking.date_requested
                else ''
            ),

        ])


    return response