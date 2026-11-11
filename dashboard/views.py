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

from datetime import date, timedelta

from django.shortcuts import render, redirect
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, JsonResponse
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

# ============================================================
# DASHBOARD HELPERS (performance)
# ============================================================

def _count_pending_refunds():
    """
    Same rules as before, but with a fixed number of queries
    (3 total) instead of several queries PER payment.
    """
    borrow_re = re.compile(r"Borrow Request #(\d+)$")
    booking_re = re.compile(
        r"^Facility booking: (.+?) on (\d{4}-\d{2}-\d{2}) \((.+?)\)$"
    )

    payments = list(
        Payment.objects
        .filter(is_archived=False)
        .exclude(due__description='')
        .select_related('due')
    )

    borrow_ids = set()
    booking_member_ids = set()
    booking_dates = set()
    parsed = []

    for payment in payments:
        description = (payment.due.description or '') if payment.due else ''
        if not description:
            continue
        borrow_m = borrow_re.search(description)
        booking_m = booking_re.search(description)
        parsed.append((payment, borrow_m, booking_m))
        if borrow_m:
            borrow_ids.add(int(borrow_m.group(1)))
        if booking_m:
            try:
                booking_dates.add(date.fromisoformat(booking_m.group(2)))
                booking_member_ids.add(payment.member_id)
            except ValueError:
                pass

    # ONE query for all candidate borrow requests
    borrows = {}
    if borrow_ids:
        borrows = {
            b.id: b
            for b in BorrowRequest.objects.filter(
                id__in=borrow_ids,
                fee_type="SECURITY_DEPOSIT",
                fee_status=FeeStatus.PAID,
                status="RETURNED",
            ).select_related('damage_report')
        }

    # ONE query for all candidate bookings
    bookings_by_key = {}
    if booking_dates:
        for booking in (
            Booking.objects
            .filter(
                member_id__in=booking_member_ids,
                booking_date__in=booking_dates,
                status__in=[BookingStatus.APPROVED, BookingStatus.CANCELLED],
            )
            .select_related('amenity')
            .order_by('-id')
        ):
            key = (booking.member_id, booking.amenity.name,
                   booking.booking_date.isoformat())
            bookings_by_key.setdefault(key, []).append(booking)

    pending = 0
    for payment, borrow_m, booking_m in parsed:
        if borrow_m:
            b = borrows.get(int(borrow_m.group(1)))
            if (
                b
                and b.member_id == payment.member_id
                and not hasattr(b, 'damage_report')
                and not b.deposit_return_reference
            ):
                pending += 1
                continue

        if booking_m:
            amenity_name, booking_date, booking_time = booking_m.groups()
            for booking in bookings_by_key.get(
                (payment.member_id, amenity_name, booking_date), []
            ):
                if (
                    booking.time_range_display() == booking_time
                    and not booking.deposit_return_reference
                ):
                    pending += 1
                    break

    return pending


def _feed_range(request):
    """start/end sent by FullCalendar (only the visible grid)."""
    today = date.today()

    def parse(value, default):
        try:
            return date.fromisoformat((value or '')[:10])
        except ValueError:
            return default

    return (
        parse(request.GET.get('start'), today - timedelta(days=45)),
        parse(request.GET.get('end'), today + timedelta(days=45)),
    )


def _booking_times(booking):
    if booking.start_time and booking.end_time:
        exact_time = (
            booking.start_time.strftime('%I:%M %p') + ' - '
            + booking.end_time.strftime('%I:%M %p')
        )
    else:
        exact_time = 'Not specified'

    day = booking.booking_date.isoformat()
    if booking.start_time:
        start, all_day = day + 'T' + booking.start_time.strftime('%H:%M:%S'), False
    else:
        start, all_day = day, True
    end = (
        day + 'T' + booking.end_time.strftime('%H:%M:%S')
        if booking.end_time else None
    )
    return exact_time, start, end, all_day


def _borrow_overlap_q(start, end):
    return Q(borrow_date__lt=end) & (
        Q(return_date__gte=start)
        | Q(return_date__isnull=True, borrow_date__gte=start)
    )


def _admin_calendar_events(start, end):
    events = []

    bookings = (
        Booking.objects
        .filter(
            status__in=[BookingStatus.APPROVED, BookingStatus.PENDING],
            is_archived=False,
            booking_date__gte=start,
            booking_date__lt=end,
        )
        .select_related('member', 'amenity')
        .order_by('booking_date', 'start_time')
    )
    for booking in bookings:
        member_name = booking.member.get_full_name() or booking.member.username
        exact_time, ev_start, ev_end, all_day = _booking_times(booking)
        color = '#0d6efd' if booking.status == BookingStatus.APPROVED else '#fd7e14'
        event = {
            'id': booking.id,
            'title': f"{booking.amenity.name} – {member_name}",
            'start': ev_start,
            'allDay': all_day,
            'backgroundColor': color,
            'borderColor': color,
            'textColor': '#ffffff',
            'extendedProps': {
                'booking_id': booking.id,
                'type': 'booking',
                'status': booking.status,
                'amenity': booking.amenity.name,
                'member': member_name,
                'date': booking.booking_date.strftime('%B %d, %Y'),
                'exact_time': exact_time,
                'slot': exact_time,
                'purpose': booking.purpose or 'N/A',
                'guests': (
                    booking.number_of_guests
                    if booking.number_of_guests is not None else 0
                ),
                'remarks': booking.admin_remarks or '',
            },
        }
        if ev_end:
            event['end'] = ev_end
        events.append(event)

    borrow_colors = {
        BorrowStatus.PENDING: '#fd7e14',
        BorrowStatus.APPROVED: '#6f42c1',
        BorrowStatus.PICKED_UP: '#0d9488',
    }
    borrows = (
        BorrowRequest.objects
        .filter(
            _borrow_overlap_q(start, end),
            is_archived=False,
            status__in=[BorrowStatus.PENDING, BorrowStatus.APPROVED, BorrowStatus.PICKED_UP],
        )
        .select_related('member', 'asset')
        .order_by('borrow_date', 'return_date')
    )
    for borrow in borrows:
        member_name = borrow.member.get_full_name() or borrow.member.username
        borrow_end = (borrow.return_date or borrow.borrow_date) + timedelta(days=1)
        color = borrow_colors.get(borrow.status, '#6c757d')
        events.append({
            'id': f'borrow-{borrow.id}',
            'title': f'{borrow.asset.name} – {member_name}',
            'start': borrow.borrow_date.isoformat(),
            'end': borrow_end.isoformat(),
            'allDay': True,
            'backgroundColor': color,
            'borderColor': color,
            'textColor': '#ffffff',
            'extendedProps': {
                'type': 'asset_borrow',
                'asset': borrow.asset.name,
                'member': member_name,
                'quantity': borrow.quantity_requested,
                'borrow_date': borrow.borrow_date.strftime('%B %d, %Y'),
                'return_date': borrow.return_date.strftime('%B %d, %Y') if borrow.return_date else 'Not specified',
                'purpose': borrow.purpose or 'N/A',
                'status': borrow.get_status_display(),
                'fee_amount': str(borrow.fee_amount),
                'fee_status': borrow.get_fee_status_display(),
            },
        })

    dues = (
        Due.objects
        .filter(is_paid=False, due_date__gte=start, due_date__lt=end)
        .select_related('member')
        .order_by('due_date', 'id')
    )
    for due in dues:
        member_name = due.member.get_full_name() or due.member.username
        is_overdue = due.is_overdue()
        label = 'Overdue' if is_overdue else 'Due'
        color = '#dc3545' if is_overdue else '#ffc107'
        events.append({
            'id': f'admin-due-{due.id}',
            'title': f'{label}: {member_name}',
            'start': due.due_date.isoformat(),
            'allDay': True,
            'backgroundColor': color,
            'borderColor': color,
            'textColor': '#ffffff' if is_overdue else '#212529',
            'extendedProps': {
                'type': 'due',
                'due_id': due.id,
                'member': member_name,
                'due_type': due.get_due_type_display(),
                'amount': str(due.amount),
                'due_date': due.due_date.strftime('%B %d, %Y'),
                'description': due.description or '',
                'status': label,
                'overdue': is_overdue,
            },
        })

    announcements = Announcement.objects.filter(
        event_date__isnull=False,
        event_date__date__gte=start,
        event_date__date__lt=end,
    )
    for a in announcements:
        event_dt = timezone.localtime(a.event_date)
        color = '#0d6efd' if a.status == AnnouncementStatus.PUBLISHED else '#6c757d'
        events.append({
            'id': f'announcement-{a.id}',
            'title': a.title,
            'start': event_dt.isoformat(),
            'allDay': False,
            'backgroundColor': color,
            'borderColor': color,
            'textColor': '#ffffff',
            'extendedProps': {
                'type': 'announcement',
                'announcement_title': a.title,
                'announcement_content': a.content,
                'event_date': event_dt.strftime('%B %d, %Y %I:%M %p'),
                'status': a.get_status_display(),
            },
        })

    return events


def _member_calendar_events(user, start, end):
    events = []
    today = date.today()

    bookings = (
        Booking.objects
        .filter(
            member=user,
            status=BookingStatus.APPROVED,
            booking_date__gte=max(today, start),
            booking_date__lt=end,
        )
        .select_related('amenity')
        .order_by('booking_date', 'start_time')
    )
    for booking in bookings:
        exact_time, ev_start, ev_end, all_day = _booking_times(booking)
        event = {
            'id': booking.id,
            'title': booking.amenity.name,
            'start': ev_start,
            'allDay': all_day,
            'color': '#198754',
            'extendedProps': {
                'booking_id': booking.id,
                'type': 'booking',
                'amenity': booking.amenity.name,
                'date': booking.booking_date.strftime('%B %d, %Y'),
                'exact_time': exact_time,
                'slot': exact_time,
                'purpose': booking.purpose or 'N/A',
                'guests': (
                    booking.number_of_guests
                    if booking.number_of_guests is not None else 0
                ),
                'status': booking.status,
                'url': '',
            },
        }
        if ev_end:
            event['end'] = ev_end
        events.append(event)

    colors = {
        BorrowStatus.PENDING: '#fd7e14',
        BorrowStatus.APPROVED: '#6f42c1',
        BorrowStatus.PICKED_UP: '#0d9488',
    }
    borrows = (
        BorrowRequest.objects
        .filter(
            _borrow_overlap_q(start, end),
            member=user,
            is_archived=False,
            status__in=[BorrowStatus.PENDING, BorrowStatus.APPROVED, BorrowStatus.PICKED_UP],
        )
        .select_related('asset')
        .order_by('borrow_date', 'return_date')
    )
    for borrow in borrows:
        borrow_end = (borrow.return_date or borrow.borrow_date) + timedelta(days=1)
        color = colors.get(borrow.status, '#6c757d')
        events.append({
            'id': f'my-borrow-{borrow.id}',
            'title': f'Asset: {borrow.asset.name}',
            'start': borrow.borrow_date.isoformat(),
            'end': borrow_end.isoformat(),
            'allDay': True,
            'backgroundColor': color,
            'borderColor': color,
            'textColor': '#ffffff',
            'extendedProps': {
                'type': 'asset_borrow',
                'asset': borrow.asset.name,
                'quantity': borrow.quantity_requested,
                'borrow_date': borrow.borrow_date.strftime('%B %d, %Y'),
                'return_date': borrow.return_date.strftime('%B %d, %Y') if borrow.return_date else 'Not specified',
                'purpose': borrow.purpose or 'N/A',
                'status': borrow.get_status_display(),
                'fee_amount': str(borrow.fee_amount),
                'fee_status': borrow.get_fee_status_display(),
            },
        })

    announcements = (
        Announcement.objects
        .filter(
            status=AnnouncementStatus.PUBLISHED,
            event_date__isnull=False,
            event_date__date__gte=start,
            event_date__date__lt=end,
        )
        .order_by('event_date')
    )
    for a in announcements:
        event_dt = timezone.localtime(a.event_date)
        events.append({
            'id': f'my-announcement-{a.id}',
            'title': a.title,
            'start': event_dt.isoformat(),
            'allDay': False,
            'backgroundColor': '#0d6efd',
            'borderColor': '#0d6efd',
            'textColor': '#ffffff',
            'extendedProps': {
                'type': 'announcement',
                'announcement_title': a.title,
                'announcement_content': a.content,
                'event_date': event_dt.strftime('%B %d, %Y %I:%M %p'),
            },
        })

    dues = Due.objects.filter(
        member=user, is_paid=False,
        due_date__gte=start, due_date__lt=end,
    ).order_by('due_date', 'id')
    for due in dues:
        overdue = due.is_overdue()
        events.append({
            'title': f"Due: {due.get_due_type_display()}",
            'start': str(due.due_date),
            'allDay': True,
            'color': '#dc3545' if overdue else '#ffc107',
            'textColor': '#ffffff' if overdue else '#212529',
            'extendedProps': {
                'type': 'due',
                'due_type': due.get_due_type_display(),
                'amount': str(due.amount),
                'due_date': due.due_date.strftime('%B %d, %Y'),
                'description': due.description or '',
                'overdue': overdue,
            },
        })

    return events


def _calendar_feed(request):
    """JSON feed: /dashboard/home/?feed=1&start=...&end=... (visible month only)."""
    start, end = _feed_range(request)
    if request.user.role == UserRole.ADMIN:
        events = _admin_calendar_events(start, end)
    else:
        events = _member_calendar_events(request.user, start, end)
    return JsonResponse(events, safe=False)


@login_required
def dashboard_home(request):

    user = request.user

    # Calendar events are loaded on demand (visible month only)
    if request.GET.get('feed') == '1':
        return _calendar_feed(request)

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

        
        # Fixed number of queries regardless of how many payments exist.
        pending_refunds = _count_pending_refunds()

        pending_bookings = (
            Booking.objects.filter(
                status=BookingStatus.PENDING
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

        from decimal import Decimal
        from collections import defaultdict

        # Build monthly NET collections from both verified cash payments
        # and successful PayMongo transactions. Refunds are deducted only
        # after they have been completed/recorded as refunded.
        net_paid_by_month = defaultdict(lambda: Decimal("0.00"))

        paid_transactions = (
            PayMongoTransaction.objects
            .filter(
                status=PayMongoTransactionStatus.PAID,
                date_paid__gte=chart_start,
                date_paid__lt=chart_end,
            )
            .select_related("due", "member")
            .prefetch_related("due__additional_fee_refunds")
        )

        verified_cash_payments = (
            Payment.objects
            .filter(
                payment_method="CASH",
                status=PaymentStatus.VERIFIED,
                date_reviewed__isnull=False,
                date_reviewed__date__gte=chart_start,
                date_reviewed__date__lt=chart_end,
            )
            .select_related("due", "member")
        )

        # Completed Additional HOA Fee refunds: match cash to its exact
        # Payment record and PayMongo to its Due, following the reports logic.
        completed_refunds = AdditionalFeeRefund.objects.filter(
            status=AdditionalFeeRefund.Status.REFUNDED
        )
        cash_refunds_by_payment = defaultdict(lambda: Decimal("0.00"))
        due_refunds_by_due = defaultdict(lambda: Decimal("0.00"))
        for refund in completed_refunds.only("payment_id", "due_id", "amount"):
            amount = Decimal(str(refund.amount or 0))
            if refund.payment_id:
                cash_refunds_by_payment[refund.payment_id] += amount
            else:
                due_refunds_by_due[refund.due_id] += amount

        # Load locally recorded asset-deposit returns/refunds.
        asset_refunds_by_id = {
            item.id: item
            for item in BorrowRequest.objects.filter(
                Q(fee_status__in=[FeeStatus.RETURNED, FeeStatus.REFUNDED])
                | Q(deposit_returned_at__isnull=False)
                | (Q(deposit_return_reference__isnull=False)
                   & ~Q(deposit_return_reference=""))
            ).only("id", "member_id", "fee_amount")
        }

        # Load facility booking deposit returns for matching against the
        # original payment description.
        booking_refund_rows = list(
            Booking.objects.filter(
                deposit_status__in=["RETURNED", "REFUNDED"],
                deposit_returned_at__isnull=False,
            ).select_related("amenity").only(
                "id", "member_id", "amenity__name", "booking_date",
                "start_time", "end_time", "deposit_refunded_amount",
                "amenity__security_deposit",
            )
        )

        def dashboard_refund_amount(member_id, description, due_id=None,
                                    cash_payment_id=None):
            description = description or ""
            amount = Decimal("0.00")

            if cash_payment_id:
                amount += cash_refunds_by_payment[cash_payment_id]
            elif due_id:
                amount += due_refunds_by_due[due_id]

            # Asset security-deposit refund.
            asset_match = re.search(r"Borrow Request #(\\d+)", description)
            if asset_match:
                borrow = asset_refunds_by_id.get(int(asset_match.group(1)))
                if borrow and borrow.member_id == member_id:
                    amount += Decimal(str(borrow.fee_amount or 0))

            # Facility booking security-deposit refund.
            booking_match = re.search(
                r"^(?:Amenity|Facility) booking: (.+?) on "
                r"(\\d{4}-\\d{2}-\\d{2})(?: \\((.+?)\\))?$",
                description,
            )
            if booking_match:
                amenity_name, booking_day, booking_time = booking_match.groups()
                booking_time = re.sub(r"\\s+", " ", (booking_time or "").strip())
                matching_bookings = []
                for booking in booking_refund_rows:
                    if (
                        booking.member_id != member_id
                        or booking.amenity.name.strip() != amenity_name.strip()
                        or booking.booking_date.isoformat() != booking_day
                    ):
                        continue
                    exact_time = (
                        re.sub(r"\\s+", " ", booking.time_range_display().strip())
                        if booking.start_time and booking.end_time else ""
                    )
                    if exact_time == booking_time:
                        matching_bookings.append(booking)

                if not matching_bookings and not booking_time:
                    same_day = [
                        booking for booking in booking_refund_rows
                        if booking.member_id == member_id
                        and booking.amenity.name.strip() == amenity_name.strip()
                        and booking.booking_date.isoformat() == booking_day
                    ]
                    if len(same_day) == 1:
                        matching_bookings = same_day

                if matching_bookings:
                    booking = matching_bookings[0]
                    booking_refund = (
                        booking.deposit_refunded_amount
                        if booking.deposit_refunded_amount is not None
                        else booking.amenity.security_deposit
                    )
                    amount += Decimal(str(booking_refund or 0))

            return amount

        def add_net_collection(paid_on, paid_amount, member_id, description,
                               due_id=None, cash_payment_id=None):
            if not paid_on:
                return
            refund_amount = dashboard_refund_amount(
                member_id,
                description,
                due_id=due_id,
                cash_payment_id=cash_payment_id,
            )
            net_paid = max(
                Decimal(str(paid_amount or 0)) - refund_amount,
                Decimal("0.00"),
            )
            key = (paid_on.year, paid_on.month)
            net_paid_by_month[key] += net_paid

        for transaction in paid_transactions:
            due = transaction.due
            add_net_collection(
                transaction.date_paid.date() if transaction.date_paid else None,
                transaction.amount,
                transaction.member_id,
                due.description if due else "",
                due_id=due.id if due else None,
            )

        for payment in verified_cash_payments:
            due = payment.due
            add_net_collection(
                payment.date_reviewed.date(),
                payment.amount_paid,
                payment.member_id,
                due.description if due else "",
                due_id=due.id if due else None,
                cash_payment_id=payment.id,
            )

        chart_labels = [
            f"{MONTH_ABBR[month - 1]} {year}"
            for year, month in month_keys
        ]

        chart_data = [
            float(net_paid_by_month.get((year, month), Decimal("0.00")))
            for year, month in month_keys
        ]

        # ----------------------------------------------------
        # ANNOUNCEMENTS
        # ----------------------------------------------------

        recent_announcements = (
            Announcement.objects
            .order_by('-date_created')[:5]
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