"""
FILE: bookings/reschedule_views.py
WHAT IT IS: Views for booking reschedule requests
WHAT IT DOES: Members request, cancel, and review the history of reschedules.
              Admins approve or reject requests.

Permissions (matches the agreed table):
  Request rescheduling ........ member + admin can open the request page
  Directly change schedule .... admin only (approval is the only way a booking moves)
  Approve / reject ............ admin only
  View history ................ member (own) + admin (all)
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render

from django.urls import reverse
from django.utils import timezone

from .models import BlockedSchedule, Booking, RescheduleRequest, RescheduleStatus
from .reschedule import (
    RescheduleError,
    apply_reschedule,
    booking_start,
    expire_stale_requests,
    get_reschedule_block_reason,
    notify_request_created,
    notify_request_reviewed,
    CUTOFF_HOURS,
    MAX_APPROVED_RESCHEDULES,
)
from .reschedule_forms import RescheduleRequestForm
from .views import admin_required

from community.services import notify_admins


# ============================================================
# MEMBER VIEWS
# ============================================================

@login_required
def reschedule_request(request, booking_id):
    """Member asks to move one of their own bookings to a new date/time."""

    booking = get_object_or_404(
        Booking.objects.select_related('amenity', 'member'),
        id=booking_id,
        member=request.user,
    )

    expire_stale_requests()

    reason = get_reschedule_block_reason(booking)
    if reason:
        messages.warning(request, reason)
        return redirect('bookings:my_bookings')

    form = RescheduleRequestForm(
        request.POST or None,
        booking=booking,
    )

    if request.method == 'POST' and form.is_valid():
        try:
            with transaction.atomic():
                # Lock the booking so two clicks cannot create two requests,
                # then re-check the rules against the locked row.
                locked = (
                    Booking.objects
                    .select_for_update()
                    .select_related('amenity', 'member')
                    .get(pk=booking.pk)
                )
                reason = get_reschedule_block_reason(locked)
                if reason:
                    messages.warning(request, reason)
                    return redirect('bookings:my_bookings')

                req = form.save(commit=False)
                req.booking = locked
                req.requested_by = request.user
                req.original_date = locked.booking_date
                req.original_start_time = locked.start_time
                req.original_end_time = locked.end_time
                req.status = RescheduleStatus.PENDING
                req.save()
        except IntegrityError:
            messages.warning(
                request,
                "A reschedule request for this booking is already pending."
            )
            return redirect('bookings:my_reschedule_requests')

        notify_request_created(req)

        messages.success(
            request,
            "Your reschedule request was sent. "
            "Your original schedule stays in place until an admin approves it."
        )
        return redirect('bookings:my_reschedule_requests')

    # Whole-day blocks are greyed out in the date picker, like the booking form.
    blocked_date_ranges = [
        {
            'from': block.start_date.isoformat(),
            'to': block.end_date.isoformat(),
        }
        for block in BlockedSchedule.objects.filter(
            amenity=booking.amenity,
            end_date__gte=timezone.localdate(),
        )
        if block.is_all_day
    ]

    return render(
        request,
        'bookings/reschedule_form.html',
        {
            'form': form,
            'booking': booking,
            'cutoff_hours': CUTOFF_HOURS,
            'max_reschedules': MAX_APPROVED_RESCHEDULES,
            'blocked_date_ranges': blocked_date_ranges,
            'booked_url': reverse(
                'bookings:booked_slots', args=[booking.amenity_id]
            ),
        },
    )


@login_required
def reschedule_cancel(request, request_id):
    """Member withdraws their own pending request."""

    if request.method != 'POST':
        return redirect('bookings:my_reschedule_requests')

    req = get_object_or_404(
        RescheduleRequest.objects.select_related('booking', 'booking__amenity'),
        id=request_id,
        requested_by=request.user,
    )

    if req.status != RescheduleStatus.PENDING:
        messages.warning(request, "Only pending requests can be cancelled.")
        return redirect('bookings:my_reschedule_requests')

    req.status = RescheduleStatus.CANCELLED
    req.save(update_fields=['status'])

    notify_admins(
        "Reschedule request cancelled",
        (
            f"{request.user.get_full_name() or request.user.username} "
            f"cancelled the reschedule request for "
            f"{req.booking.amenity.name} on {req.original_date}."
        ),
        '/bookings/admin/reschedules/',
    )

    messages.success(request, "Your reschedule request was cancelled.")
    return redirect('bookings:my_reschedule_requests')


@login_required
def my_reschedule_requests(request):
    """Member's own reschedule history."""

    expire_stale_requests()

    status_filter = request.GET.get('status', 'ALL')
    valid = {value for value, _ in RescheduleStatus.choices}

    qs = (
        RescheduleRequest.objects
        .filter(requested_by=request.user)
        .select_related('booking', 'booking__amenity')
    )
    if status_filter in valid:
        qs = qs.filter(status=status_filter)
    else:
        status_filter = 'ALL'

    page_obj = Paginator(qs, 10).get_page(request.GET.get('page'))

    return render(
        request,
        'bookings/my_reschedule_requests.html',
        {
            'requests': page_obj,
            'page_obj': page_obj,
            'status_filter': status_filter,
            'status_choices': RescheduleStatus.choices,
        },
    )


# ============================================================
# ADMIN VIEWS
# ============================================================

@admin_required
def admin_reschedule_requests(request):
    """Admin sees every reschedule request (pending by default)."""

    expire_stale_requests()

    status_filter = request.GET.get('status', 'PENDING')
    valid = {value for value, _ in RescheduleStatus.choices}

    qs = (
        RescheduleRequest.objects
        .select_related(
            'booking', 'booking__amenity', 'requested_by', 'reviewed_by'
        )
    )
    if status_filter in valid:
        qs = qs.filter(status=status_filter)
    else:
        status_filter = 'ALL'

    page_obj = Paginator(qs, 10).get_page(request.GET.get('page'))

    return render(
        request,
        'bookings/admin_reschedule_requests.html',
        {
            'requests': page_obj,
            'page_obj': page_obj,
            'status_filter': status_filter,
            'status_choices': RescheduleStatus.choices,
            'pending_count': RescheduleRequest.objects.filter(
                status=RescheduleStatus.PENDING
            ).count(),
        },
    )


@admin_required
def admin_reschedule_approve(request, request_id):
    """Admin approves a request. This is what actually moves the booking."""

    if request.method != 'POST':
        return redirect('bookings:admin_reschedule_requests')

    try:
        req = apply_reschedule(
            request_id,
            request.user,
            remarks=request.POST.get('admin_remarks', ''),
        )
    except RescheduleError as exc:
        messages.error(request, str(exc))
        return redirect('bookings:admin_reschedule_requests')

    notify_request_reviewed(req, approved=True)
    messages.success(request, "Reschedule approved. The booking was moved.")
    return redirect('bookings:admin_reschedule_requests')


@admin_required
def admin_reschedule_reject(request, request_id):
    """Admin rejects a request. A reason is required. The booking is unchanged."""

    if request.method != 'POST':
        return redirect('bookings:admin_reschedule_requests')

    remarks = (request.POST.get('admin_remarks') or '').strip()
    if not remarks:
        messages.error(request, "Please enter a reason for rejecting the request.")
        return redirect('bookings:admin_reschedule_requests')

    with transaction.atomic():
        req = get_object_or_404(
            RescheduleRequest.objects.select_for_update(),
            id=request_id,
        )
        if req.status != RescheduleStatus.PENDING:
            messages.warning(request, "This request has already been reviewed.")
            return redirect('bookings:admin_reschedule_requests')

        req.status = RescheduleStatus.REJECTED
        req.admin_remarks = remarks
        req.reviewed_by = request.user
        req.reviewed_at = timezone.now()
        req.save(update_fields=[
            'status', 'admin_remarks', 'reviewed_by', 'reviewed_at',
        ])

    notify_request_reviewed(req, approved=False)
    messages.success(request, "Reschedule request rejected.")
    return redirect('bookings:admin_reschedule_requests')