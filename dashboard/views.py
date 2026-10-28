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
from django.db.models import Q, Count

from accounts.models import CustomUser, UserRole
from payments.models import (
    Due, DueType, PayMongoTransaction,
    PayMongoTransactionStatus, Payment, PaymentStatus, AdditionalFeeRefund,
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

        pending_approvals = CustomUser.objects.filter(
            is_approved=False,
            is_active=False,
            email_verified=True,
            is_deleted=False,
        ).exclude(
            role=UserRole.ADMIN
        ).count()
        
        open_complaints = (
            Complaint.objects.exclude(
                status=ComplaintStatus.RESOLVED
            ).count()
        )
        
        # ----------------------------------------------------
        # COMPLAINT ANALYTICS — DATABASE AGGREGATION
        # ----------------------------------------------------

        complaint_ranking_rows = list(
            Complaint.objects
            .values(
                'submitted_by_id',
                'submitted_by__first_name',
                'submitted_by__last_name',
                'submitted_by__username',
            )
            .annotate(total=Count('id'))
            .order_by('-total', 'submitted_by__username')[:5]
        )

        total_complaints = Complaint.objects.count()

        complaint_ranking = []
        complaint_chart_labels = []
        complaint_chart_data = []

        for row in complaint_ranking_rows:
            full_name = (
                f"{row['submitted_by__first_name'] or ''} "
                f"{row['submitted_by__last_name'] or ''}"
            ).strip()

            name = full_name or row['submitted_by__username'] or 'Unknown User'
            count = row['total']

            complaint_ranking.append({
                'name': name,
                'count': count,
            })

            complaint_chart_labels.append(name)
            complaint_chart_data.append(count)

        top_five_total = sum(
            item['count'] for item in complaint_ranking
        )

        others_count = max(0, total_complaints - top_five_total)

        if others_count > 0:
            complaint_chart_labels.append('Others')
            complaint_chart_data.append(others_count)

        
        # Match the active Payment Submissions > To Refund tab exactly.
        # Count eligible Payment records (not Booking/BorrowRequest records).
        pending_refunds = 0
        refundable_payment_rows = (
            Payment.objects
            .filter(is_archived=False)
            .select_related('member', 'due')
            .order_by('-date_submitted')
        )

        for payment in refundable_payment_rows:
            due = payment.due
            description = (due.description or '') if due else ''
            if not description:
                continue

            borrow_match = re.search(
                r"Borrow Request #(\d+)$",
                description,
            )
            if borrow_match:
                borrow_request = (
                    BorrowRequest.objects
                    .filter(
                        id=borrow_match.group(1),
                        member=payment.member,
                        fee_type="SECURITY_DEPOSIT",
                        fee_status=FeeStatus.PAID,
                        status="RETURNED",
                    )
                    .first()
                )
                if (
                    borrow_request
                    and not hasattr(borrow_request, 'damage_report')
                    and not borrow_request.deposit_return_reference
                ):
                    pending_refunds += 1
                    continue

            # Keep this pattern identical to attach_refund_details() in
            # payments/views.py so the dashboard and tab classify the same rows.
            booking_match = re.search(
                r"^Facility booking: (.+?) on (\\d{4}-\\d{2}-\\d{2}) \\((.+?)\\)$",
                description,
            )
            if booking_match:
                amenity_name, booking_date, booking_time = booking_match.groups()
                bookings = (
                    Booking.objects
                    .filter(
                        member=payment.member,
                        amenity__name=amenity_name,
                        booking_date=booking_date,
                        status__in=[BookingStatus.APPROVED, BookingStatus.CANCELLED],
                    )
                    .select_related('amenity')
                    .order_by('-id')
                )
                for booking in bookings:
                    if (
                        booking.time_range_display() == booking_time
                        and not booking.deposit_return_reference
                    ):
                        pending_refunds += 1
                        break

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
            ],
            is_archived=False,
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
                
                
                'complaint_ranking': complaint_ranking,
                'complaint_chart_labels': json.dumps(complaint_chart_labels),
                'complaint_chart_data': json.dumps(complaint_chart_data),
                'total_complaints': total_complaints,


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


    # PayMongo collections
    payments_qs = PayMongoTransaction.objects.filter(
        status=PayMongoTransactionStatus.PAID
    )

    if month:
        payments_qs = payments_qs.filter(date_paid__month=month)

    if year:
        payments_qs = payments_qs.filter(date_paid__year=year)

    paymongo_total = (
        payments_qs.aggregate(total=Sum('amount'))['total'] or 0
    )
    paymongo_count = payments_qs.count()

    # Cash collections recorded by the admin
    cash_qs = Payment.objects.filter(
        payment_method='CASH',
        status=PaymentStatus.VERIFIED,
        date_reviewed__isnull=False,
    )

    if month:
        cash_qs = cash_qs.filter(date_reviewed__month=month)

    if year:
        cash_qs = cash_qs.filter(date_reviewed__year=year)

    cash_total = (
        cash_qs.aggregate(total=Sum('amount_paid'))['total'] or 0
    )
    cash_count = cash_qs.count()

    # Combined collections; PayMongo is counted only once.
    total_collected = paymongo_total + cash_total
    payment_count = paymongo_count + cash_count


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
    from decimal import Decimal
    from django.conf import settings

    month = request.GET.get('month', '')
    year = request.GET.get('year', '')

    filename = 'payments_report'
    if year:
        filename += f"_{year}"
    if month:
        filename += f"_{month.zfill(2)}"
    filename += '.csv'

    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    writer = csv.writer(response)

    writer.writerow([
        'Member',
        'Payment Source',
        'Due Type',
        'Description',
        'Amount Due',
        'Paid',
        'Refund',
        'Net Paid',
        'Reference #',
        'Status',
        'Date Paid',
        'Refund Status',
        'Refund Method',
        'Refund Reference',
        'Refund Date',
        'Refund Remarks',
    ])

    # Load recorded deposit returns/refunds once, then match them to the
    # original payment using the description saved on its Due record.
    asset_refunds = {
        br.id: br
        for br in BorrowRequest.objects.select_related('asset', 'member').filter(
            Q(fee_status__in=[FeeStatus.RETURNED, FeeStatus.REFUNDED])
            | Q(deposit_returned_at__isnull=False)
            | (Q(deposit_return_reference__isnull=False) & ~Q(deposit_return_reference=''))
        )
    }

    booking_refunds = {}
    for booking in Booking.objects.select_related('amenity', 'member').filter(
        deposit_status__in=['RETURNED', 'REFUNDED'],
        deposit_returned_at__isnull=False,
    ):
        booking_time = (
            re.sub(r'\s+', ' ', booking.time_range_display().strip())
            if booking.start_time and booking.end_time
            else ''
        )
        key = (
            booking.member_id,
            booking.amenity.name.strip(),
            booking.booking_date.isoformat(),
            booking_time,
        )
        booking_refunds[key] = booking

    refund_cache = {}

    def get_refund_details(member_id, description, paid_amount, due=None, payment_record=None):
        """Return refund metadata for recorded deposit and Other HOA Fee refunds."""
        refund_status = ''
        refund_method = ''
        refund_reference = ''
        refund_date = ''
        refund_remarks = ''
        refund_amount = Decimal('0.00')

        # Other HOA Fee refunds are recorded in AdditionalFeeRefund and linked
        # to the original Payment. Use only completed refunds for this exact
        # payment so a refund is not accidentally applied to another payment
        # for the same Due.
        additional_refunds = []
        pending_additional = []
        if payment_record is not None or due is not None:
            additional_qs = AdditionalFeeRefund.objects.filter(
                status__in=[
                    AdditionalFeeRefund.Status.PENDING,
                    AdditionalFeeRefund.Status.REFUNDED,
                ]
            )
            if payment_record is not None:
                # Cash rows: match the exact payment.
                additional_qs = additional_qs.filter(payment_id=payment_record.pk)
            else:
                # PayMongo rows have no Payment object here: match by due.
                additional_qs = additional_qs.filter(due_id=due.pk)
            all_additional = list(additional_qs.order_by('created_at', 'id'))
            additional_refunds = [
                item for item in all_additional
                if item.status == AdditionalFeeRefund.Status.REFUNDED
            ]
            pending_additional = [
                item for item in all_additional
                if item.status == AdditionalFeeRefund.Status.PENDING
            ]

            if pending_additional and not additional_refunds:
                # Requested but not yet confirmed (e.g. waiting for PayMongo).
                refund_status = 'Pending'
                refund_method = ', '.join(dict.fromkeys(
                    item.get_method_display() for item in pending_additional
                    if item.method
                ))
                refund_reference = ', '.join(
                    item.reference or item.paymongo_refund_id or ''
                    for item in pending_additional
                    if item.reference or item.paymongo_refund_id
                )
                refund_remarks = ' | '.join(
                    item.remarks for item in pending_additional if item.remarks
                )

            if additional_refunds:
                refund_amount = sum(
                    (Decimal(str(item.amount or 0)) for item in additional_refunds),
                    Decimal('0.00'),
                )
                refund_status = 'Refunded'
                # Keep all recorded methods/references/remarks visible if there
                # are multiple completed refund records.
                refund_method = ', '.join(dict.fromkeys(
                    item.get_method_display() for item in additional_refunds
                    if item.method
                ))
                refund_reference = ', '.join(
                    item.reference or item.paymongo_refund_id or ''
                    for item in additional_refunds
                    if item.reference or item.paymongo_refund_id
                )
                latest_refund = max(
                    additional_refunds,
                    key=lambda item: item.refunded_at or item.created_at,
                )
                refund_date = (
                    (latest_refund.refunded_at or latest_refund.created_at).strftime('%Y-%m-%d')
                    if (latest_refund.refunded_at or latest_refund.created_at) else ''
                )
                refund_remarks = ' | '.join(
                    item.remarks for item in additional_refunds if item.remarks
                )

        description = description or ''
        asset_match = re.search(r'Borrow Request #(\d+)', description)
        if asset_match:
            borrow_request = asset_refunds.get(int(asset_match.group(1)))
            if borrow_request and borrow_request.member_id == member_id:
                refund_status = 'Refunded'
                refund_method = borrow_request.deposit_return_method or ''
                refund_reference = borrow_request.deposit_return_reference or ''
                refund_date = (
                    borrow_request.deposit_returned_at.strftime('%Y-%m-%d')
                    if borrow_request.deposit_returned_at else ''
                )
                refund_remarks = borrow_request.deposit_return_remarks or ''
                # The model records the original security deposit, not a
                # separate partial-refund amount for asset deposits.
                refund_amount = borrow_request.fee_amount or Decimal('0.00')

        if not refund_status:
            booking_match = re.search(
                r'^(?:Amenity|Facility) booking: (.+?) on '
                r'(\d{4}-\d{2}-\d{2})(?: \((.+?)\))?$',
                description,
            )
            if booking_match:
                amenity_name, booking_date, booking_time = booking_match.groups()
                amenity_name = amenity_name.strip()
                booking_time = re.sub(r'\s+', ' ', (booking_time or '').strip())
                key = (member_id, amenity_name, booking_date, booking_time)
                booking = booking_refunds.get(key)

                # If the payment description omits the time, match only if
                # one returned booking exists for that member/facility/date.
                if not booking and not booking_time:
                    matches = [
                        item for refund_key, item in booking_refunds.items()
                        if refund_key[0] == member_id
                        and refund_key[1] == amenity_name
                        and refund_key[2] == booking_date
                    ]
                    if len(matches) == 1:
                        booking = matches[0]

                if booking:
                    refund_status = 'Refunded'
                    refund_method = booking.deposit_return_method or ''
                    refund_reference = booking.deposit_return_reference or ''
                    refund_date = (
                        booking.deposit_returned_at.strftime('%Y-%m-%d')
                        if booking.deposit_returned_at else ''
                    )
                    refund_remarks = booking.deposit_return_remarks or ''
                    if booking.deposit_refunded_amount is not None:
                        refund_amount = booking.deposit_refunded_amount
                    else:
                        # For recorded full cash returns, use the configured
                        # deposit amount when no explicit actual amount exists.
                        refund_amount = booking.amenity.security_deposit or Decimal('0.00')

        # If a PayMongo refund reference is recorded, use the actual amount
        # from PayMongo (API amounts are in centavos). If unavailable, keep
        # the amount recorded locally rather than inventing another value.
        if refund_status == 'Refunded' and refund_reference and refund_method.lower() in ('paymongo', 'paymongo refund'):
            if refund_reference not in refund_cache:
                try:
                    import requests
                    refund_response = requests.get(
                        f"https://api.paymongo.com/v1/refunds/{refund_reference}",
                        auth=(settings.PAYMONGO_SECRET_KEY, ''),
                        timeout=15,
                    )
                    if refund_response.status_code < 400:
                        attributes = refund_response.json().get('data', {}).get('attributes', {})
                        actual_amount = attributes.get('amount')
                        refund_cache[refund_reference] = (
                            Decimal(str(actual_amount)) / Decimal('100')
                            if actual_amount is not None else None
                        )
                    else:
                        refund_cache[refund_reference] = None
                except Exception:
                    refund_cache[refund_reference] = None
            if refund_cache[refund_reference] is not None:
                refund_amount = refund_cache[refund_reference]

        refund_amount = max(Decimal(str(refund_amount or 0)), Decimal('0.00'))
        paid_amount = Decimal(str(paid_amount or 0))
        net_paid = max(paid_amount - refund_amount, Decimal('0.00'))

        return {
            'amount': refund_amount,
            'status': refund_status,
            'method': refund_method,
            'reference': refund_reference,
            'date': refund_date,
            'remarks': refund_remarks,
            'net_paid': net_paid,
        }

    report_rows = []

    transactions = PayMongoTransaction.objects.select_related(
        'member', 'due'
    ).filter(status=PayMongoTransactionStatus.PAID).order_by('-date_paid', '-date_created')

    if month:
        transactions = transactions.filter(date_paid__month=month)
    if year:
        transactions = transactions.filter(date_paid__year=year)

    for transaction in transactions:
        due = transaction.due
        paid_amount = Decimal(str(transaction.amount or 0))
        description = (due.description or '') if due else ''
        refund = get_refund_details(transaction.member_id, description, paid_amount, due=due)
        refund_amount = refund['amount']

        status = 'PAID'
        if refund_amount > 0:
            status = 'REFUNDED' if refund['net_paid'] == 0 else 'PARTIALLY REFUNDED'
        elif refund['status'] == 'Pending':
            status = 'REFUND PENDING'

        report_rows.append((
            transaction.date_paid or transaction.date_created,
            [
                transaction.member.get_full_name() or transaction.member.username,
                'PayMongo',
                due.get_due_type_display() if due else '',
                description,
                due.amount if due else 0,
                paid_amount,
                -refund_amount if refund_amount > 0 else Decimal('0.00'),
                refund['net_paid'],
                transaction.reference_number or transaction.payment_id or '',
                status,
                transaction.date_paid.strftime('%Y-%m-%d') if transaction.date_paid else '',
                refund['status'],
                refund['method'],
                refund['reference'],
                refund['date'],
                refund['remarks'],
            ],
        ))

    cash_payments = Payment.objects.filter(
        payment_method='CASH',
        status=PaymentStatus.VERIFIED,
        date_reviewed__isnull=False,
    ).select_related('member', 'due').order_by('-date_reviewed')

    if month:
        cash_payments = cash_payments.filter(date_reviewed__month=month)
    if year:
        cash_payments = cash_payments.filter(date_reviewed__year=year)

    for payment in cash_payments:
        due = payment.due
        paid_amount = Decimal(str(payment.amount_paid or 0))
        description = (due.description or '') if due else ''
        refund = get_refund_details(payment.member_id, description, paid_amount, due=due, payment_record=payment)
        refund_amount = refund['amount']

        status = 'PAID'
        if refund_amount > 0:
            status = 'REFUNDED' if refund['net_paid'] == 0 else 'PARTIALLY REFUNDED'
        elif refund['status'] == 'Pending':
            status = 'REFUND PENDING'

        report_rows.append((
            payment.date_reviewed,
            [
                payment.member.get_full_name() or payment.member.username,
                'Cash',
                due.get_due_type_display() if due else '',
                description,
                due.amount if due else 0,
                paid_amount,
                -refund_amount if refund_amount > 0 else Decimal('0.00'),
                refund['net_paid'],
                payment.reference_number or '',
                status,
                payment.date_reviewed.strftime('%Y-%m-%d') if payment.date_reviewed else '',
                refund['status'],
                refund['method'],
                refund['reference'],
                refund['date'],
                refund['remarks'],
            ],
        ))

    # Combine PayMongo and Cash records, newest payment first.
    report_rows.sort(key=lambda item: (item[0] is not None, item[0]), reverse=True)
    for _, row in report_rows:
        writer.writerow(row)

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