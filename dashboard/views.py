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
import re

from datetime import date

from django.shortcuts import render, redirect
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.utils import timezone
from django.db.models import Q

from accounts.models import CustomUser, UserRole
from payments.models import (
    Due, DueType, PayMongoTransaction, PayMongoTransactionStatus, Payment,
)
from assets.models import Asset, BorrowRequest, BorrowStatus, FeeStatus
from bookings.models import Booking, BookingStatus
from community.models import Announcement, AnnouncementStatus, Complaint, ComplaintStatus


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

def index_redirect(_request):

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

        from django.db.models import Sum
        from django.db.models.functions import ExtractYear, ExtractMonth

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

        
        # Count active payment records that are eligible for the To Refund tab.
        # Load related records in batches to avoid a query per payment row.
        refundable_payment_rows = list(
            Payment.objects
            .filter(is_archived=False)
            .select_related('member', 'due')
            .order_by('-date_submitted')
        )

        borrow_ids = set()
        booking_keys = set()
        parsed_payment_links = {}

        borrow_pattern = re.compile(r"Borrow Request #(\d+)$")
        booking_pattern = re.compile(
            r"^Amenity booking: (.+?) on (\d{4}-\d{2}-\d{2}) \((.+?)\)$"
        )

        for payment in refundable_payment_rows:
            description = (payment.due.description or '').strip() if payment.due else ''
            if not description:
                continue

            borrow_match = borrow_pattern.search(description)
            if borrow_match:
                borrow_id = int(borrow_match.group(1))
                borrow_ids.add(borrow_id)
                parsed_payment_links[payment.id] = ('borrow', borrow_id)
                continue

            booking_match = booking_pattern.match(description)
            if booking_match:
                amenity_name, booking_date, booking_time = booking_match.groups()
                key = (payment.member_id, amenity_name, booking_date, booking_time)
                booking_keys.add(key)
                parsed_payment_links[payment.id] = ('booking', key)

        borrow_requests = {
            request_obj.id: request_obj
            for request_obj in BorrowRequest.objects.filter(
                id__in=borrow_ids,
                fee_type='SECURITY_DEPOSIT',
                fee_status=FeeStatus.PAID,
                status=BorrowStatus.RETURNED,
            ).prefetch_related('damage_report')
        } if borrow_ids else {}

        # Load candidate bookings once. Preserve the payment-list behavior:
        # use the newest matching booking that has no refund reference.
        candidate_bookings = list(
            Booking.objects
            .filter(
                status__in=[BookingStatus.APPROVED, BookingStatus.CANCELLED],
            )
            .select_related('member', 'amenity')
            .order_by('-id')
        )
        bookings_by_key = {}
        for booking in candidate_bookings:
            key = (
                booking.member_id,
                booking.amenity.name,
                booking.booking_date.isoformat(),
                booking.time_range_display(),
            )
            bookings_by_key.setdefault(key, []).append(booking)

        pending_refunds = 0
        for payment in refundable_payment_rows:
            link = parsed_payment_links.get(payment.id)
            if not link:
                continue

            link_type, link_value = link
            if link_type == 'borrow':
                borrow_request = borrow_requests.get(link_value)
                if (
                    borrow_request
                    and borrow_request.member_id == payment.member_id
                    and not hasattr(borrow_request, 'damage_report')
                    and not borrow_request.deposit_return_reference
                ):
                    pending_refunds += 1
                continue

            matching_bookings = bookings_by_key.get(link_value, [])
            if any(not booking.deposit_return_reference for booking in matching_bookings):
                pending_refunds += 1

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
        # Fetch the six monthly totals with ONE database query
        # instead of one aggregate query per month.

        MONTH_ABBR = [
            'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
            'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec',
        ]

        today = date.today()

        month_keys = []
        year = today.year
        month = today.month

        for _ in range(6):
            month_keys.append((year, month))

            month -= 1
            if month == 0:
                month = 12
                year -= 1

        month_keys.reverse()

        first_year, first_month = month_keys[0]
        next_year, next_month = month_keys[-1]

        if next_month == 12:
            next_year += 1
            next_month = 1
        else:
            next_month += 1

        chart_start = date(first_year, first_month, 1)
        chart_end = date(next_year, next_month, 1)

        payment_totals = (
            PayMongoTransaction.objects
            .filter(
                status=PayMongoTransactionStatus.PAID,
                date_paid__gte=chart_start,
                date_paid__lt=chart_end,
            )
            .annotate(
                payment_year=ExtractYear('date_paid'),
                payment_month=ExtractMonth('date_paid'),
            )
            .values('payment_year', 'payment_month')
            .annotate(total=Sum('amount'))
        )

        payment_totals_by_month = {
            (int(row['payment_year']), int(row['payment_month'])):
                float(row['total'] or 0)
            for row in payment_totals
        }

        chart_labels = [
            f"{MONTH_ABBR[month - 1]} {year}"
            for year, month in month_keys
        ]

        chart_data = [
            payment_totals_by_month.get((year, month), 0)
            for year, month in month_keys
        ]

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
                    booking.start_time.strftime('%I:%M %p')
                    + ' - '
                    + booking.end_time.strftime('%I:%M %p')
                )

            else:

                exact_time = 'Not specified'

            # ------------------------------------------------
            # EVENT START
            # ------------------------------------------------

            if booking.start_time:

                event_start = (
                    booking.booking_date.isoformat()
                    + 'T'
                    + booking.start_time.strftime('%H:%M:%S')
                )

                is_all_day = False

            else:

                event_start = booking.booking_date.isoformat()

                is_all_day = True

            # ------------------------------------------------
            # EVENT END
            # ------------------------------------------------

            event_end = None

            if booking.end_time:

                event_end = (
                    booking.booking_date.isoformat()
                    + 'T'
                    + booking.end_time.strftime('%H:%M:%S')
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

                    'remarks':
                        booking.admin_remarks
                        or '',
                },
            }

            if event_end:
                event['end'] = event_end

            calendar_events.append(event)

        # ----------------------------------------------------
        # ADMIN RENDER
        # ----------------------------------------------------

        return render(
            request,
            'dashboard/admin_dashboard.html',
            {
                'pending_count':
                    pending_approvals,

                'pending_refunds':
                    pending_refunds,

                'pending_bookings':
                    pending_bookings,

                'open_complaints':
                    open_complaints,

                'chart_labels':
                    json.dumps(chart_labels),

                'chart_data':
                    json.dumps(chart_data),

                'recent_announcements':
                    recent_announcements,

                'calendar_events':
                    json.dumps(calendar_events),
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
        # Materialize once so count, overdue checking, and
        # calendar generation reuse the same database result.

        unpaid_dues = list(
            Due.objects.filter(
                member=user,
                is_paid=False,
            ).order_by('due_date', 'id')
        )
        
        
        unpaid_dues_count = sum(
            1
            for due in unpaid_dues
            if due.due_date.year < today.year
            or (
                due.due_date.year == today.year
                and due.due_date.month <= today.month
            )
        )

        

        
        monthly_due = next(
            (
                due for due in unpaid_dues
                if due.due_type == DueType.MONTHLY
            ),
            None
        )
        
        monthly_due_days_left = None
        monthly_due_days_overdue = None

        if monthly_due:
            monthly_due_days_left = (
                monthly_due.due_date - today
            ).days

            if monthly_due_days_left < 0:
                monthly_due_days_overdue = abs(
                    monthly_due_days_left
                )
                

        # ----------------------------------------------------
        # DELINQUENCY
        # ----------------------------------------------------

        is_delinquent = (
            bool(unpaid_dues)
            and any(
                due.is_overdue()
                for due in unpaid_dues
            )
        )
        
        # ====================================================
        # RECENT ANNOUNCEMENTS
        # ====================================================


        recent_announcements = (
            Announcement.objects
            .filter(status=AnnouncementStatus.PUBLISHED)
            .order_by('-date_created')[:5]
        )

        # ====================================================
        # ACTIVE BOOKINGS
        # ====================================================

        active_bookings = (
            Booking.objects
            .filter(
                member=user,
                status=BookingStatus.APPROVED,
                booking_date__gte=today,
            )
            .filter(
                Q(booking_date__gt=today)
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
                booking_date__gte=today,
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
                    booking.start_time.strftime('%I:%M %p')
                    + ' - '
                    + booking.end_time.strftime('%I:%M %p')
                )

            else:

                exact_time = 'Not specified'

            # ------------------------------------------------
            # CALENDAR START
            # ------------------------------------------------

            if booking.start_time:

                event_start = (
                    booking.booking_date.isoformat()
                    + 'T'
                    + booking.start_time.strftime('%H:%M:%S')
                )

                is_all_day = False

            else:

                event_start = booking.booking_date.isoformat()

                is_all_day = True

            # ------------------------------------------------
            # CALENDAR END
            # ------------------------------------------------

            event_end = None

            if booking.end_time:

                event_end = (
                    booking.booking_date.isoformat()
                    + 'T'
                    + booking.end_time.strftime('%H:%M:%S')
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
                event['end'] = event_end

            calendar_events.append(event)

        # ====================================================
        # MEMBER DUE CALENDAR
        # ====================================================

        for due in unpaid_dues:

            overdue = due.is_overdue()

            calendar_events.append({

                'title':
                    f"Due: "
                    f"{due.get_due_type_display()}",

                'start':
                    str(due.due_date),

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
                        str(due.amount),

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
                
                'monthly_due':
                    monthly_due,
                'monthly_due_days_left': 
                    monthly_due_days_left,

                'monthly_due_days_overdue':
                    monthly_due_days_overdue,
                
                'recent_announcements':
                    recent_announcements,


                'calendar_events':
                    json.dumps(calendar_events),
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

    payments_qs = PayMongoTransaction.objects.filter(
        status=PayMongoTransactionStatus.PAID
    )


    if month:

        payments_qs = (
            payments_qs.filter(
                date_paid__month=month
            )
        )


    if year:

        payments_qs = (
            payments_qs.filter(
                date_paid__year=year
            )
        )


    total_collected = (

        payments_qs.aggregate(
            total=Sum(
                'amount'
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
        'Payment Source',
        'Due Type',
        'Description',
        'Amount Due',
        'Amount Paid',
        'Refund Amount',
        'Net Amount',
        'Reference #',
        'Status',
        'Date Paid',
        'Refund Status',
        'Refund Method',
        'Refund Reference',
        'Refund Date',
        'Refund Remarks',
    ])

    # Export PayMongo transactions only; manual payment submissions are no longer used.

    # ============================================================
    # PAYMONGO PAYMENTS
    # ============================================================

    from decimal import Decimal
    from django.conf import settings

    transactions = (
        PayMongoTransaction.objects
        .select_related('member', 'due')
        .filter(status='PAID')
        .order_by('-date_paid', '-date_created')
    )

    if month:
        transactions = transactions.filter(
            date_paid__month=month
        )

    if year:
        transactions = transactions.filter(
            date_paid__year=year
        )

    # Preload refund records so the CSV does not perform a DB query
    # for every PayMongo transaction.
    asset_refunds = {
        br.id: br
        for br in (
            BorrowRequest.objects
            .select_related('asset', 'member')
            .filter(
                fee_type='SECURITY_DEPOSIT',
                fee_status__in=[
                    FeeStatus.RETURNED,
                    FeeStatus.REFUNDED,
                ],
                deposit_returned_at__isnull=False,
            )
        )
    }

    booking_refunds = {}

    for booking in (
        Booking.objects
        .select_related('amenity', 'member')
        .filter(
            deposit_status='RETURNED',
            deposit_returned_at__isnull=False,
        )
    ):
        booking_time = (
            booking.time_range_display()
            if booking.start_time and booking.end_time
            else ''
        )

        key = (
            booking.member_id,
            booking.amenity.name,
            booking.booking_date.isoformat(),
            booking_time,
        )

        booking_refunds[key] = booking

    # Cache PayMongo refund amounts during this export.
    refund_cache = {}

    for transaction in transactions:

        refund_status = ''
        refund_method = ''
        refund_reference = ''
        refund_date = ''
        refund_remarks = ''
        refund_amount = Decimal('0')

        description = transaction.due.description or ''

        # ========================================================
        # EXACT ASSET REFUND
        # ========================================================

        asset_match = re.search(
            r'Borrow Request #(\d+)',
            description
        )

        if asset_match:
            borrow_request_id = int(asset_match.group(1))
            asset_refund = asset_refunds.get(borrow_request_id)

            if (
                asset_refund
                and asset_refund.member_id == transaction.member_id
            ):
                refund_status = 'Refunded'
                refund_method = (
                    asset_refund.deposit_return_method or ''
                )
                refund_reference = (
                    asset_refund.deposit_return_reference or ''
                )
                refund_date = (
                    asset_refund.deposit_returned_at.strftime('%Y-%m-%d')
                    if asset_refund.deposit_returned_at
                    else ''
                )
                refund_remarks = (
                    asset_refund.deposit_return_remarks or ''
                )

        # ========================================================
        # EXACT BOOKING / LIGHTS REFUND
        # ========================================================

        if not refund_status:

            booking_match = re.search(
                r'^Amenity booking: (.+?) on '
                r'(\d{4}-\d{2}-\d{2})'
                r'(?: \((.+?)\))?$',
                description
            )

            if booking_match:

                amenity_name = booking_match.group(1)
                booking_date = booking_match.group(2)
                booking_time = booking_match.group(3) or ''

                key = (
                    transaction.member_id,
                    amenity_name,
                    booking_date,
                    booking_time,
                )

                exact_booking = booking_refunds.get(key)

                # If the description has no time, only match when
                # exactly one refunded booking exists that day.
                if not exact_booking and not booking_time:

                    matches = [
                        booking
                        for refund_key, booking in booking_refunds.items()
                        if (
                            refund_key[0] == transaction.member_id
                            and refund_key[1] == amenity_name
                            and refund_key[2] == booking_date
                        )
                    ]

                    if len(matches) == 1:
                        exact_booking = matches[0]

                if exact_booking:
                    refund_status = 'Refunded'
                    refund_method = (
                        exact_booking.deposit_return_method or ''
                    )
                    refund_reference = (
                        exact_booking.deposit_return_reference or ''
                    )
                    refund_date = (
                        exact_booking.deposit_returned_at.strftime('%Y-%m-%d')
                        if exact_booking.deposit_returned_at
                        else ''
                    )
                    refund_remarks = (
                        exact_booking.deposit_return_remarks or ''
                    )

        # ========================================================
        # ACTUAL PAYMONGO REFUND AMOUNT
        #
        # PayMongo refund amounts are stored in centavos.
        # This supports both full and partial refunds.
        # ========================================================

        if refund_reference:

            if refund_reference not in refund_cache:

                try:
                    import requests
                    refund_response = requests.get(
                        f"https://api.paymongo.com/v1/refunds/{refund_reference}",
                        auth=(settings.PAYMONGO_SECRET_KEY, ''),
                        timeout=15,
                    )

                    if refund_response.status_code < 400:

                        refund_data = (
                            refund_response.json()
                            .get('data', {})
                        )

                        refund_attributes = (
                            refund_data.get('attributes', {})
                        )

                        actual_amount = (
                            refund_attributes.get('amount')
                        )

                        if actual_amount is not None:
                            refund_cache[refund_reference] = (
                                Decimal(str(actual_amount))
                                / Decimal('100')
                            )
                        else:
                            refund_cache[refund_reference] = Decimal('0')

                    else:
                        refund_cache[refund_reference] = Decimal('0')

                except Exception:
                    # Do not invent a refund amount when PayMongo
                    # cannot be queried.
                    refund_cache[refund_reference] = Decimal('0')

            refund_amount = refund_cache[refund_reference]

        amount_paid = transaction.amount or Decimal('0')

        net_amount = amount_paid - refund_amount

        if net_amount < 0:
            net_amount = Decimal('0')

        # ========================================================
        # WRITE PAYMONGO ROW
        # ========================================================

        writer.writerow([
            (
                transaction.member.get_full_name()
                or transaction.member.username
            ),

            'PayMongo',

            transaction.due.get_due_type_display(),

            description,

            transaction.due.amount,

            amount_paid,

            refund_amount,

            net_amount,

            (
                transaction.reference_number
                or transaction.payment_id
                or ''
            ),

            transaction.status,

            (
                transaction.date_paid.strftime('%Y-%m-%d')
                if transaction.date_paid
                else ''
            ),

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
def export_assets_csv(_request):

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
def export_bookings_csv(_request):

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