"""
FILE: bookings/reschedule.py
WHAT IT IS: Rules and helper functions for booking reschedule requests
WHAT IT DOES: Decides who can request a reschedule, validates the new slot,
              applies an approved reschedule, and expires stale requests
WHY IT EXISTS: The same rules are needed by the member form, the My Bookings
               page, and the admin approval screen, so they live in one place.

Business rules (each can be changed with a setting in settings.py):
  RESCHEDULE_CUTOFF_HOURS    default 48  - request must be made this many hours
                                           before the booking starts
  RESCHEDULE_MAX_PER_BOOKING default 2   - approved reschedules allowed per booking
  RESCHEDULE_EXPIRE_HOURS    default 24  - an unreviewed request expires once the
                                           booking is this close to starting

Other rules:
  - Only PENDING or APPROVED bookings can be rescheduled.
  - Only one pending request per booking.
  - The new slot must keep the same total price (same amenity, same cost).
  - The new slot must be free (no APPROVED booking overlaps it), inside the
    amenity's available hours, and not blocked by the admin.
  - No reschedule while a PayMongo checkout for the booking is still pending.
  - The original booking is NOT changed until an admin approves the request.
"""

from datetime import datetime, timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from activity.models import Activity
from community.services import notify_admins, notify_user
from payments.models import (
    Due,
    DueType,
    PayMongoTransaction,
    PayMongoTransactionStatus,
)

from .models import (
    BlockedSchedule,
    Booking,
    BookingStatus,
    RescheduleRequest,
    RescheduleStatus,
)


CUTOFF_HOURS = getattr(settings, 'RESCHEDULE_CUTOFF_HOURS', 48)
MAX_APPROVED_RESCHEDULES = getattr(settings, 'RESCHEDULE_MAX_PER_BOOKING', 2)
EXPIRE_HOURS = getattr(settings, 'RESCHEDULE_EXPIRE_HOURS', 24)

ACTIVE_BOOKING_STATUSES = (BookingStatus.PENDING, BookingStatus.APPROVED)


class RescheduleError(Exception):
    """Raised when a reschedule cannot be applied. The message is user-facing."""


# ------------------------------------------------------------
# Small helpers
# ------------------------------------------------------------

def _aware(day, clock):
    return timezone.make_aware(
        datetime.combine(day, clock),
        timezone.get_current_timezone(),
    )


def booking_start(booking):
    """Aware datetime when the booking starts, or None if it has no times."""
    if booking.booking_date and booking.start_time:
        return _aware(booking.booking_date, booking.start_time)
    return None


def format_time_range(start, end):
    """Same format as Booking.time_range_display()."""
    return f"{start.strftime('%I:%M %p')} - {end.strftime('%I:%M %p')}"


def booking_description(booking, day=None, start=None, end=None):
    """
    The text used to link a booking to its Due.

    With no extra arguments it describes the booking as it is now.
    With day/start/end it describes the booking as it WILL be after a reschedule.
    The format must match payments/views.py and bookings/views.py exactly.
    """
    if day is None and start is None and end is None:
        return (
            f"Facility booking: {booking.amenity.name} "
            f"on {booking.booking_date} ({booking.time_range_display()})"
        )
    return (
        f"Facility booking: {booking.amenity.name} "
        f"on {day} ({format_time_range(start, end)})"
    )


def has_pending_checkout(booking):
    """True when a PayMongo checkout is open for this booking's unpaid due."""
    return PayMongoTransaction.objects.filter(
        member=booking.member,
        status=PayMongoTransactionStatus.PENDING,
        due__due_type=DueType.AMENITY,
        due__is_paid=False,
        due__description=booking_description(booking),
    ).exists()


# ------------------------------------------------------------
# Can this booking be rescheduled at all?
# ------------------------------------------------------------

def get_reschedule_block_reason(booking, now=None, skip_pending_check=False):
    """
    Return a message explaining why a reschedule request cannot be made
    for this booking, or None when a request is allowed.
    """
    now = now or timezone.localtime()

    if booking.status not in ACTIVE_BOOKING_STATUSES:
        return "Only pending or approved bookings can be rescheduled."

    start = booking_start(booking)
    if start is None or not booking.end_time:
        return "This booking has no scheduled time, so it cannot be rescheduled."

    if start - now < timedelta(hours=CUTOFF_HOURS):
        return (
            f"Reschedule requests must be made at least {CUTOFF_HOURS} hours "
            f"before the booking starts."
        )

    approved_count = booking.reschedule_requests.filter(
        status=RescheduleStatus.APPROVED
    ).count()
    if approved_count >= MAX_APPROVED_RESCHEDULES:
        return (
            f"This booking has already been rescheduled "
            f"{MAX_APPROVED_RESCHEDULES} time(s), which is the maximum."
        )

    if not skip_pending_check and booking.reschedule_requests.filter(
        status=RescheduleStatus.PENDING
    ).exists():
        return "A reschedule request for this booking is already pending."

    if has_pending_checkout(booking):
        return (
            "A PayMongo checkout for this booking is still open. "
            "Finish or let it expire before requesting a reschedule."
        )

    return None


def annotate_reschedule_state(bookings, now=None):
    """
    Attach .pending_reschedule and .can_reschedule to each booking so the
    My Bookings template can show the right button.
    """
    now = now or timezone.localtime()
    bookings = list(bookings)
    if not bookings:
        return

    expire_stale_requests()

    pending_map = {
        req.booking_id: req
        for req in RescheduleRequest.objects.filter(
            booking_id__in=[b.id for b in bookings],
            status=RescheduleStatus.PENDING,
        )
    }

    for booking in bookings:
        booking.pending_reschedule = pending_map.get(booking.id)
        booking.can_reschedule = (
            booking.pending_reschedule is None
            and get_reschedule_block_reason(
                booking, now=now, skip_pending_check=True
            ) is None
        )


# ------------------------------------------------------------
# Is the requested slot acceptable?
# ------------------------------------------------------------

def check_new_slot(booking, day, start, end, now=None):
    """
    Validate the requested date and times for a booking.
    Returns an error message, or None when the slot is acceptable.
    """
    now = now or timezone.localtime()

    if not (day and start and end):
        return "Choose a date, a start time, and an end time."

    if end <= start:
        return "End time must be after start time."

    if day < now.date():
        return "The new date cannot be in the past."

    if _aware(day, start) <= now:
        return "The new time must be in the future."

    if (
        day == booking.booking_date
        and start == booking.start_time
        and end == booking.end_time
    ):
        return "The new schedule is the same as your current booking."

    amenity = booking.amenity

    if amenity.available_from and start < amenity.available_from:
        return (
            f"Booking cannot start before "
            f"{amenity.available_from.strftime('%I:%M %p')}."
        )

    if amenity.available_until and end > amenity.available_until:
        return (
            f"Booking cannot end after "
            f"{amenity.available_until.strftime('%I:%M %p')}."
        )

    conflict = (
        Booking.objects
        .filter(
            amenity=amenity,
            booking_date=day,
            status=BookingStatus.APPROVED,
            start_time__lt=end,
            end_time__gt=start,
        )
        .exclude(pk=booking.pk)
        .exists()
    )
    if conflict:
        return (
            "That time range is already booked. "
            "Please choose a different time."
        )

    blocked_schedules = BlockedSchedule.objects.filter(
        amenity=amenity,
        start_date__lte=day,
        end_date__gte=day,
    )
    for block in blocked_schedules:
        if block.is_all_day:
            return "This facility is unavailable on the selected date."
        if block.start_time < end and block.end_time > start:
            return (
                "The selected time overlaps with a blocked schedule. "
                "Please choose another time."
            )

    # Same price rule: price an unsaved copy of the booking at the new slot
    # using the same total_fee logic that creates the Due.
    probe = Booking(
        member=booking.member,
        amenity=amenity,
        booking_date=day,
        start_time=start,
        end_time=end,
    )
    if probe.total_fee != booking.total_fee:
        return (
            f"A reschedule must keep the same total of "
            f"PHP {booking.total_fee:,.2f}. The selected time would cost "
            f"PHP {probe.total_fee:,.2f}. Choose a slot with the same duration "
            f"and the same free-hours overlap."
        )

    return None


# ------------------------------------------------------------
# Approve a request (changes the booking)
# ------------------------------------------------------------

def apply_reschedule(reschedule_id, admin_user, remarks=''):
    """
    Approve a reschedule request and move the booking.

    Everything happens in one transaction, and the slot is re-checked at the
    moment of approval because it may have been taken since the request.
    Raises RescheduleError (user-facing message) when it cannot be applied.
    Returns the updated RescheduleRequest.
    """
    now = timezone.localtime()

    with transaction.atomic():
        try:
            req = (
                RescheduleRequest.objects
                .select_for_update()
                .get(pk=reschedule_id)
            )
        except RescheduleRequest.DoesNotExist:
            raise RescheduleError("This reschedule request no longer exists.")

        if req.status != RescheduleStatus.PENDING:
            raise RescheduleError("This request has already been reviewed.")

        booking = (
            Booking.objects
            .select_for_update()
            .select_related('amenity', 'member')
            .get(pk=req.booking_id)
        )

        if booking.status not in ACTIVE_BOOKING_STATUSES:
            raise RescheduleError(
                "The booking is no longer active, so it cannot be rescheduled."
            )

        current_start = booking_start(booking)
        if current_start is None or current_start <= now:
            raise RescheduleError(
                "The original booking has already started, "
                "so it can no longer be rescheduled."
            )

        error = check_new_slot(
            booking,
            req.requested_date,
            req.requested_start_time,
            req.requested_end_time,
            now=now,
        )
        if error:
            raise RescheduleError(error)

        if has_pending_checkout(booking):
            raise RescheduleError(
                "The member has an open PayMongo checkout for this booking. "
                "Try again after it is paid or has expired."
            )

        old_description = booking_description(booking)
        new_description = booking_description(
            booking,
            req.requested_date,
            req.requested_start_time,
            req.requested_end_time,
        )

        # Move the booking.
        booking.booking_date = req.requested_date
        booking.start_time = req.requested_start_time
        booking.end_time = req.requested_end_time
        update_fields = ['booking_date', 'start_time', 'end_time']

        # An unpaid approved booking must still be payable before it starts.
        deadline_changed = False
        if booking.payment_deadline:
            latest_deadline = booking_start(booking) - timedelta(minutes=1)
            if booking.payment_deadline > latest_deadline:
                booking.payment_deadline = latest_deadline
                update_fields.append('payment_deadline')
                deadline_changed = True

        booking.save(update_fields=update_fields)

        # Keep the payment link intact: the Due is found by this description.
        # This covers unpaid dues, paid dues, and refund lookups.
        dues = Due.objects.filter(
            member=booking.member,
            due_type=DueType.AMENITY,
            description=old_description,
        )
        dues.update(description=new_description)

        if deadline_changed:
            Due.objects.filter(
                member=booking.member,
                due_type=DueType.AMENITY,
                description=new_description,
                is_paid=False,
            ).update(due_date=booking.payment_deadline.date())

        req.status = RescheduleStatus.APPROVED
        req.admin_remarks = (remarks or '').strip()
        req.reviewed_by = admin_user
        req.reviewed_at = now
        req.save(update_fields=[
            'status', 'admin_remarks', 'reviewed_by', 'reviewed_at',
        ])

    return req


# ------------------------------------------------------------
# Expire requests nobody reviewed
# ------------------------------------------------------------

def expire_stale_requests():
    """
    Close pending requests that can no longer be acted on:
      - the booking was cancelled/rejected, or
      - the booking is now within RESCHEDULE_EXPIRE_HOURS of starting.
    The original schedule stands in both cases.
    """
    now = timezone.localtime()

    pending = (
        RescheduleRequest.objects
        .filter(status=RescheduleStatus.PENDING)
        .select_related('booking', 'booking__amenity', 'requested_by')
    )

    for req in pending:
        booking = req.booking
        reason = None

        if booking.status not in ACTIVE_BOOKING_STATUSES:
            reason = "The booking is no longer active."
        else:
            start = booking_start(booking)
            if start is None or start - now <= timedelta(hours=EXPIRE_HOURS):
                reason = (
                    f"The request was not reviewed before the booking came "
                    f"within {EXPIRE_HOURS} hours. Your original schedule stands."
                )

        if not reason:
            continue

        req.status = RescheduleStatus.EXPIRED
        req.admin_remarks = reason
        req.reviewed_at = now
        req.save(update_fields=['status', 'admin_remarks', 'reviewed_at'])

        if booking.status in ACTIVE_BOOKING_STATUSES:
            notify_user(
                req.requested_by,
                "Reschedule request expired",
                (
                    f"Your reschedule request for {booking.amenity.name} "
                    f"on {booking.booking_date} expired. {reason}"
                ),
                '/bookings/my-reschedules/',
            )


# ------------------------------------------------------------
# Notifications used by the views
# ------------------------------------------------------------

def notify_request_created(req):
    booking = req.booking
    member = req.requested_by
    name = member.get_full_name() or member.username

    Activity.objects.create(
        user=member,
        activity_type='BOOKING',
        title='Reschedule Requested',
        description=(
            f'You asked to move {booking.amenity.name} from '
            f'{req.original_date} to {req.requested_date}.'
        ),
        status='Pending',
    )
    notify_admins(
        "Reschedule request",
        (
            f"{name} asked to move {booking.amenity.name} from "
            f"{req.original_date} to {req.requested_date}."
        ),
        '/bookings/admin/reschedules/',
    )


def notify_request_reviewed(req, approved):
    booking = req.booking
    member = req.requested_by

    if approved:
        title = 'Reschedule Approved'
        message = (
            f"Your reschedule for {booking.amenity.name} was approved. "
            f"New schedule: {booking.booking_date} "
            f"({booking.time_range_display()})."
        )
        status = 'Approved'
    else:
        title = 'Reschedule Rejected'
        message = (
            f"Your reschedule request for {booking.amenity.name} was rejected. "
            f"Your original schedule stands."
        )
        if req.admin_remarks:
            message += f" Reason: {req.admin_remarks}"
        status = 'Rejected'

    Activity.objects.create(
        user=member,
        activity_type='BOOKING',
        title=title,
        description=message,
        status=status,
    )
    notify_user(member, title, message, '/bookings/my-reschedules/')