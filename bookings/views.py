"""
FILE: bookings/views.py
WHAT IT IS: View functions for the bookings app
WHAT IT DOES: Handles amenity listings, booking requests, and admin management
WHY IT EXISTS: Each URL needs a view to process the request and return a response.

Views defined here:
  --- Member views ---
  amenity_list        → browse all available amenities
  booking_submit      → submit a booking request for an amenity
  my_bookings         → view your own booking history
  booking_cancel      → cancel one of your own bookings

  --- Admin views ---
  admin_amenity_list   → manage all amenities
  admin_amenity_add    → add a new amenity
  admin_amenity_edit   → edit an amenity
  admin_amenity_delete → delete an amenity
  admin_bookings_list  → all booking requests with filter
  admin_approve        → approve booking
  admin_reject         → reject booking
"""

from django.conf import settings
from django.db.models import Q
from django.shortcuts import (
    render,
    redirect,
    get_object_or_404,
)

from django.contrib.auth.decorators import login_required
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.contrib import messages
from django.core.paginator import Paginator
from django.http import JsonResponse
from django.urls import reverse
from django.utils import timezone

from datetime import datetime, timedelta
from decimal import Decimal

from .models import (
    Amenity,
    Booking,
    BookingStatus,
    BlockedSchedule,
    RescheduleRequest,
    RescheduleStatus,
)

from activity.models import Activity

from .forms import (
    AmenityForm,
    BookingForm,
    CancellationForm,
    BookingReviewForm,
    BookingRejectForm,
    BlockedScheduleForm
)

from accounts.models import UserRole


import requests
from payments.models import (
    Due,
    DueType,
    PayMongoTransaction,
    PayMongoTransactionStatus,

)

from community.services import (
    notify_admins,
    notify_user,
)


# ============================================================
# HELPER — SYNC PAYMONGO BOOKING REFUNDS
# ============================================================

def sync_pending_paymongo_booking_refunds():
    """
    Checks bookings whose PayMongo refund was already requested
    but whose webhook has not yet updated deposit_status.

    If PayMongo reports the refund as succeeded, mark the booking
    RETURNED immediately and create the same member/admin
    notifications used by the webhook.
    """

    pending_bookings = (
        Booking.objects
        .filter(
            deposit_status='PENDING',
            deposit_return_reference__startswith='ref_',
        )
        .select_related('member', 'amenity')
    )

    for booking in pending_bookings:

        refund_id = booking.deposit_return_reference

        try:
            response = requests.get(
                f"https://api.paymongo.com/v1/refunds/{refund_id}",
                auth=(
                    settings.PAYMONGO_SECRET_KEY,
                    ""
                ),
                timeout=15,
            )

            if response.status_code >= 400:
                continue

            data = response.json()
            refund_data = data.get("data", {})
            refund_attributes = refund_data.get("attributes", {})
            refund_status = refund_attributes.get("status")
            refund_amount = (
                Decimal(str(refund_attributes.get("amount", 0)))
                / Decimal("100")
            )

        except (requests.RequestException, ValueError):
            continue

        if refund_status != "succeeded":
            continue

        # Prevent duplicate updates/notifications.
        if booking.deposit_status == "RETURNED":
            continue

        booking.deposit_status = "RETURNED"
        booking.deposit_return_method = "PayMongo"
        booking.deposit_refunded_amount = refund_amount
        booking.deposit_returned_at = timezone.now()
        booking.deposit_return_remarks = (
            f"PayMongo refund successful. "
            f"Refund amount: ₱{refund_amount:,.2f}. "
            f"Refund ID: {refund_id}."
        )

        booking.save(
            update_fields=[
                "deposit_status",
                "deposit_return_method",
                "deposit_refunded_amount",
                "deposit_returned_at",
                "deposit_return_remarks",
            ]
        )

        member_name = (
            booking.member.get_full_name()
            or booking.member.username
        )

        notify_user(
            booking.member,
            "Booking refund successful",
            (
                f"Your refund for {booking.amenity.name} "
                f"on {booking.booking_date} "
                f"has been successfully refunded through PayMongo."
            ),
            "/bookings/my-bookings/",
        )

        notify_admins(
            "Booking refund completed",
            (
                f"{member_name}'s refund for "
                f"{booking.amenity.name} on "
                f"{booking.booking_date} was successfully "
                f"refunded through PayMongo."
            ),
            "/bookings/admin/requests/?category=facility&status=APPROVED",
        )

# ============================================================
# HELPER — AUTO-CANCEL PENDING BOOKINGS
# ============================================================

def auto_cancel_pending_bookings():
    """
    Automatically cancels pending bookings when:

    1. The booking date has already passed.
    2. Another booking for the same amenity, date, and
       overlapping time has already been approved.

    The member is notified when the booking is automatically cancelled.
    """

    today = timezone.now().date()

    
    now = timezone.localtime()
    
    # ============================================================
    # CANCEL APPROVED BOOKINGS WITH EXPIRED PAYMENT DEADLINES
    # ============================================================

    approved_bookings = (
        Booking.objects
        .filter(
            status=BookingStatus.APPROVED,
            payment_deadline__isnull=False,
            payment_deadline__lte=now,
        )
        .select_related('member', 'amenity')
    )

    for booking in approved_bookings:
        booking_description = (
            f"Facility booking: "
            f"{booking.amenity.name} "
            f"on {booking.booking_date} "
            f"({booking.time_range_display()})"
        )

        unpaid_booking_due = Due.objects.filter(
            member=booking.member,
            due_type=DueType.AMENITY,
            description=booking_description,
            is_paid=False,
        ).first()

        # Continue only if an unpaid booking fee exists.
        if not unpaid_booking_due:
            continue

        # Cancel the approved booking.
        booking.status = BookingStatus.CANCELLED
        booking.save(update_fields=['status'])

        # Cancel any pending PayMongo transaction.
        PayMongoTransaction.objects.filter(
            due=unpaid_booking_due,
            member=booking.member,
            status=PayMongoTransactionStatus.PENDING,
        ).update(
            status=PayMongoTransactionStatus.CANCELLED
        )

        # Remove the unpaid booking fee.
        unpaid_booking_due.delete()
        
        cancellation_description = (
            f"Your booking for {booking.amenity.name} "
            f"on {booking.booking_date} "
            f"({booking.time_range_display()}) "
            f"was automatically cancelled because "
            f"the payment deadline passed without payment."
        )

        if not Activity.objects.filter(
            user=booking.member,
            activity_type='BOOKING',
            title='Booking Automatically Cancelled',
            description=cancellation_description,
        ).exists():
            Activity.objects.create(
                user=booking.member,
                activity_type='BOOKING',
                title='Booking Automatically Cancelled',
                description=cancellation_description,
                status='Cancelled',
            )

        # Notify the member.
        notify_user(
            booking.member,
            "Booking Automatically Cancelled",
            (
                f"Your booking for {booking.amenity.name} "
                f"on {booking.booking_date} "
                f"({booking.time_range_display()}) "
                f"was automatically cancelled because "
                f"the payment deadline passed without payment."
            ),
            "/bookings/my-bookings/",
        )

        # Notify the administrators.
        notify_admins(
            "Booking Automatically Cancelled",
            (
                f"{booking.member.get_full_name() or booking.member.username}'s "
                f"booking for {booking.amenity.name} on "
                f"{booking.booking_date} was cancelled because "
                f"the payment deadline passed without payment."
            ),
            "/bookings/admin/requests/?category=facility&status=ALL",
        )
        
    # ============================================================
    #  CANCEL PENDING BOOKINGS WHOSE BOOKING DATE/TIME HAS PASSED
    # ============================================================
    
    pending_bookings = (
        Booking.objects
        .filter(
            status=BookingStatus.PENDING,
        )
        .select_related('member', 'amenity')
    )

    for booking in pending_bookings:

        if not booking.start_time:
            continue

        booking_start = timezone.make_aware(
            datetime.combine(
                booking.booking_date,
                booking.start_time,
            ),
            timezone.get_current_timezone(),
        )

        # If the scheduled booking start time has already passed,
        # the admin can no longer approve the request.
        if now >= booking_start:

            booking.status = BookingStatus.CANCELLED
            booking.save(update_fields=['status'])

            # ---------------------------------------------------------
            # CANCEL UNPAID AMENITY DUE / PAYMONGO TRANSACTION
            # ---------------------------------------------------------
            # If the booking was cancelled before payment was completed,
            # the member must no longer be asked to pay for this booking.

            booking_description = (
                f"Facility booking: "
                f"{booking.amenity.name} "
                f"on "
                f"{booking.booking_date} "
                f"({booking.time_range_display()})"
            )

            unpaid_booking_due = (
                Due.objects
                .filter(
                    member=booking.member,
                    due_type=DueType.AMENITY,
                    description=booking_description,
                    is_paid=False,
                )
                .first()
            )

            # Decide the cancellation reason before deleting the unpaid Due.
            # If an unpaid amenity Due exists, the booking was not paid for;
            # otherwise, it was simply left pending until its start time passed.
            cancelled_for_unpaid_payment = unpaid_booking_due is not None

            if unpaid_booking_due:

                # Cancel any pending PayMongo checkout linked to this Due.
                PayMongoTransaction.objects.filter(
                    due=unpaid_booking_due,
                    member=booking.member,
                    status=PayMongoTransactionStatus.PENDING,
                ).update(
                    status=PayMongoTransactionStatus.CANCELLED
                )

                # Remove the unpaid Due because the booking itself was cancelled.
                unpaid_booking_due.delete()

            if cancelled_for_unpaid_payment:
                cancellation_reason = 'the payment deadline passed without payment.'
            else:
                cancellation_reason = 'the scheduled booking time has already passed.'

            cancellation_description = (
                f'Your booking for {booking.amenity.name} '
                f'on {booking.booking_date} '
                f'({booking.time_range_display()}) '
                f'was automatically cancelled because {cancellation_reason}'
            )

            # Create exactly one activity for this automatic cancellation.
            Activity.objects.create(
                user=booking.member,
                activity_type='BOOKING',
                title='Booking Automatically Cancelled',
                description=cancellation_description,
                status='Cancelled',
            )

            notify_user(
                booking.member,
                'Booking Automatically Cancelled',
                cancellation_description,
                '/bookings/my-bookings/',
            )
    # ============================================================
    # 2. CANCEL PENDING BOOKINGS THAT CONFLICT
    #    WITH AN APPROVED BOOKING
    # ============================================================

    pending_bookings = (
        Booking.objects
        .filter(
            status=BookingStatus.PENDING,
            booking_date__gte=today,
        )
        .select_related('member', 'amenity')
    )

    for pending in pending_bookings:

        if not pending.start_time or not pending.end_time:
            continue

        conflict_exists = (
            Booking.objects
            .filter(
                amenity=pending.amenity,
                booking_date=pending.booking_date,
                status=BookingStatus.APPROVED,
                start_time__lt=pending.end_time,
                end_time__gt=pending.start_time,
            )
            .exclude(
                id=pending.id
            )
            .exists()
        )

        if conflict_exists:

            pending.status = BookingStatus.CANCELLED
            pending.save(update_fields=['status'])
            
            Activity.objects.create(
                user=pending.member,
                activity_type='BOOKING',
                title='Booking Automatically Cancelled',
                description=(
                    f'Your booking for {pending.amenity.name} '
                    f'on {pending.booking_date} '
                    f'({pending.time_range_display()}) '
                    f'was automatically cancelled because another '
                    f'booking for the same time has already been approved.'
                ),
                status='Cancelled',
            )

            notify_user(
                pending.member,
                "Booking automatically cancelled",
                (
                    f"Your booking for {pending.amenity.name} "
                    f"on {pending.booking_date} "
                    f"({pending.time_range_display()}) "
                    f"was automatically cancelled because another "
                    f"booking for the same time has already been approved."
                ),
                '/bookings/my-bookings/',
            )
            notify_admins(
            "Booking Automatically Cancelled",
            (
                f"{pending.member.get_full_name() or pending.member.username} "
                f"had a booking for {pending.amenity.name} "
                f"on {pending.booking_date} "
                f"({pending.time_range_display()}) automatically cancelled "
                f"because another booking for the same time has already been approved."
            ),
            "/bookings/admin/requests/?category=facility&status=ALL",
        )
# ============================================================
# HELPER — ADMIN ACCESS CHECK
# ============================================================


def admin_required(view_func):
    """Decorator to restrict a view to ADMIN role users only."""

    def wrapper(request, *args, **kwargs):

        if not request.user.is_authenticated:
            return redirect('accounts:login')

        if request.user.role != UserRole.ADMIN:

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
# MEMBER VIEWS
# ============================================================


# ------------------------------------------------------------
# MEMBER — AMENITY LIST
# ------------------------------------------------------------
@xframe_options_sameorigin
@login_required
def amenity_list(request):
    """Shows active amenities and facilities filtered by type to members."""

    # Retrieve the category type from the URL query string (?type=facility or ?type=equipment)
    # Defaults to 'facility' if no query parameter is provided
    item_type = request.GET.get('type', 'facility')

    # Filter amenities based on active status and selected category
    amenities = Amenity.objects.filter(
        is_active=True,
        category=item_type
    )
    has_overdue_payment = Due.objects.filter(
        member=request.user,
        is_paid=False,
        due_date__lt=timezone.localdate()
    ).exists()

    return render(
    request,
    'bookings/amenity_list.html',
    {
        'amenities': amenities,
        'current_type': item_type,
        'has_overdue_payment': has_overdue_payment,
    }
)
# ------------------------------------------------------------
# MEMBER — SUBMIT BOOKING
# ------------------------------------------------------------

@login_required
@xframe_options_sameorigin
def booking_submit(request, amenity_id):
    """
    Shows the booking form for a specific amenity
    and handles submission.

    GET  → Show form
    POST → Validate and save booking
    """

    amenity = get_object_or_404(
        Amenity,
        id=amenity_id,
        is_active=True
    )

    if request.method == 'POST':

        form = BookingForm(
            request.POST,
            amenity=amenity
        )

        if form.is_valid():

            booking = form.save(
                commit=False
            )

            # ============================================================
            # CHECK ADMIN-DEFINED AVAILABLE BOOKING TIME
            # ============================================================

            if (
                amenity.available_from
                and booking.start_time < amenity.available_from
            ):
                form.add_error(
                    'start_time',
                    f"Booking cannot start before "
                    f"{amenity.available_from.strftime('%I:%M %p')}."
                )

            elif (
                amenity.available_until
                and booking.end_time > amenity.available_until
            ):
                form.add_error(
                    'end_time',
                    f"Booking cannot end after "
                    f"{amenity.available_until.strftime('%I:%M %p')}."
                )

            # ============================================================
            # SAVE ONLY IF WITHIN AVAILABLE TIME
            # ============================================================

            if not form.errors:

                booking.member = request.user
                booking.amenity = amenity
                booking.status = BookingStatus.PENDING

                # Preserve the deposit amount at booking time so later facility-rate
                # edits do not change the amount eligible for refund.
                booking.security_deposit_amount = (
                    Decimal(str(amenity.security_deposit or 0)).quantize(Decimal('0.01'))
                )

                # Set the correct initial deposit status.
                if amenity.security_deposit and amenity.security_deposit > 0:
                    booking.deposit_status = 'HELD'
                else:
                    booking.deposit_status = 'NOT_REQUIRED'

                booking.save()
                
                Activity.objects.create(
                    user=request.user,
                    activity_type='BOOKING',
                    title='Booking Request Submitted',
                    description=(
                        f'Your booking request for {amenity.name} '
                        f'on {booking.booking_date} was submitted.'
                    ),
                    status='Pending',
                )

                messages.success(
                    request,
                    f"Your booking request for "
                    f"'{amenity.name}' has been submitted. "
                    f"Please wait for admin approval."
                )

                notify_admins(
                    "New booking request",
                    (
                        f"{request.user.get_full_name() or request.user.username} "
                        f"requested {amenity.name} "
                        f"on {booking.booking_date}."
                    ),
                    '/bookings/admin/requests/',
                )

                if request.GET.get('modal') == '1':
                    return redirect(
                        f"{reverse('bookings:booking_submit', args=[amenity.id])}"
                        f"?modal=1&success=1"
                    )

                return redirect(
                    f"{reverse('bookings:my_bookings')}"
                    f"?payment_for={booking.id}"
                )

    else:

        form = BookingForm(
            amenity=amenity
        )

    # ADD THIS HERE
    blocked_date_ranges = [
        {
            'from': block.start_date.isoformat(),
            'to': block.end_date.isoformat(),
        }
        for block in BlockedSchedule.objects.filter(
            amenity=amenity,
            end_date__gte=timezone.localdate(),
        )
        if block.is_all_day
    ]


    return render(
        request,
        'bookings/booking_form.html',
        {
            'form': form,
            'amenity': amenity,
            'blocked_date_ranges': blocked_date_ranges,

            'booked_url':
                request.build_absolute_uri(
                    f"/bookings/book/"
                    f"{amenity.id}/booked-slots/"
                ),
        }
    )
# ------------------------------------------------------------
# MEMBER — BOOKED TIME RANGES
# ------------------------------------------------------------
@xframe_options_sameorigin
@login_required
def booked_slots(request, amenity_id):
    """
    Return approved booked ranges
    for selected amenity and date.
    """

    amenity = get_object_or_404(
        Amenity,
        id=amenity_id,
        is_active=True
    )

    booking_date = (
        request.GET.get('date')
    )

    bookings = (
        Booking.objects
        .filter(
            amenity=amenity,
            booking_date=booking_date,
            status=BookingStatus.APPROVED,
            start_time__isnull=False,
            end_time__isnull=False,
        )
        .order_by(
            'start_time'
        )
    )

    # Reschedule page: ignore the member's own booking so they can move
    # to a time that overlaps their current slot.
    exclude_id = request.GET.get('exclude', '')
    if exclude_id.isdigit():
        bookings = bookings.exclude(pk=int(exclude_id))

    return JsonResponse({
        'booked': [

            {
                'start':
                    booking.start_time.strftime(
                        '%H:%M'
                    ),

                'end':
                    booking.end_time.strftime(
                        '%H:%M'
                    ),

                'label':
                    booking.time_range_display(),
            }

            for booking in bookings
        ]
    })


# ------------------------------------------------------------
# MEMBER — MY BOOKINGS
# ------------------------------------------------------------
@xframe_options_sameorigin

@login_required
def my_bookings(request):
    """
    Shows the logged-in member's active or archived booking history.
    Members can archive only bookings whose scheduled date/time has passed.
    """
    sync_pending_paymongo_booking_refunds()
    auto_cancel_pending_bookings()

    viewing_archived = request.GET.get('view') == 'archived'

    if request.method == 'POST' and request.POST.get('action') == 'archive_selected':
        selected_ids = request.POST.getlist('booking_ids')
        now = timezone.localtime()
        today = now.date()

        eligible_bookings = Booking.objects.filter(
            member=request.user,
            is_archived=False,
            id__in=selected_ids,
        ).filter(
            Q(status=BookingStatus.CANCELLED)
            | Q(booking_date__lt=today)
            | Q(booking_date=today, end_time__isnull=False, end_time__lte=now.time())
        )
        archived_count = eligible_bookings.update(is_archived=True)
        if archived_count:
            messages.success(request, f'{archived_count} booking(s) archived successfully.')
        else:
            messages.warning(request, 'Select at least one cancelled or past booking to archive.')
        return redirect('bookings:my_bookings')

    if request.method == 'POST' and request.POST.get('action') == 'restore_selected':
        selected_ids = request.POST.getlist('booking_ids')
        restored_count = Booking.objects.filter(
            member=request.user,
            is_archived=True,
            id__in=selected_ids,
        ).update(is_archived=False)
        if restored_count:
            messages.success(request, f'{restored_count} booking(s) restored successfully.')
        else:
            messages.warning(request, 'Select at least one archived booking to restore.')
        return redirect(f"{reverse('bookings:my_bookings')}?view=archived")

    today = timezone.localdate()
    now_time = timezone.localtime().time()
    bookings_qs = (
        Booking.objects
        .filter(member=request.user, is_archived=viewing_archived)
        .select_related('amenity')
    )

    paginator = Paginator(bookings_qs, 10)
    page_obj = paginator.get_page(request.GET.get('page'))

    for booking in page_obj:
        booking.can_archive = (
            not viewing_archived
            and (
                booking.status == BookingStatus.CANCELLED
                or booking.booking_date < today
                or (
                    booking.booking_date == today
                    and booking.end_time is not None
                    and booking.end_time <= now_time
                )
            )
        )
        # Default to no checkout button unless a matching unpaid Due exists.
        booking.payment_due = None

    # Attach the exact unpaid amenity Due to each booking on the current page.
    # Matching the full description avoids accidentally using another booking's
    # Due when the member has multiple bookings for the same facility.
    if not viewing_archived and page_obj.object_list:
        unpaid_amenity_dues = Due.objects.filter(
            member=request.user,
            due_type=DueType.AMENITY,
            is_paid=False,
            is_archived=False,
        ).order_by('-date_created')

        dues_by_description = {}
        for due in unpaid_amenity_dues:
            dues_by_description.setdefault(due.description, due)

        for booking in page_obj:
            if (
                booking.status == BookingStatus.APPROVED
                and booking.total_fee
                and booking.total_fee > 0
            ):
                booking_description = (
                    f"Facility booking: {booking.amenity.name} "
                    f"on {booking.booking_date} "
                    f"({booking.time_range_display()})"
                )
                booking.payment_due = dues_by_description.get(booking_description)

    # Reschedule state for the Reschedule / Cancel request buttons.
    if not viewing_archived:
        from .reschedule import annotate_reschedule_state
        annotate_reschedule_state(page_obj)

    payment_booking = None
    payment_due = None
    payment_booking_id = request.GET.get('payment_for')

    
    if not viewing_archived and page_obj.object_list:
        booking_ids = [
            booking.id
            for booking in page_obj
            if (
                booking.status == BookingStatus.APPROVED
                and booking.total_fee
                and booking.total_fee > 0
            )
        ]

        for booking in page_obj:
            if booking.id not in booking_ids:
                continue

            booking_description = (
                f"Facility booking: {booking.amenity.name} "
                f"on {booking.booking_date} "
                f"({booking.time_range_display()})"
            )

            booking.payment_due = (
                Due.objects.filter(
                    member=request.user,
                    due_type=DueType.AMENITY,
                    description=booking_description,
                    is_paid=False,
                    is_archived=False,
                )
                .order_by("-date_created")
                .first()
            )

    return render(
        request,
        'bookings/my_bookings.html',
        {
            'bookings': page_obj,
            'page_obj': page_obj,
            'payment_booking': payment_booking,
            'payment_due': payment_due,
            'viewing_archived': viewing_archived,
        }
    )


# ------------------------------------------------------------
# MEMBER — CANCEL BOOKING
# ------------------------------------------------------------

@login_required
def booking_cancel(request, booking_id):
    """
    Member cancels own PENDING or APPROVED booking.
    """

    booking = get_object_or_404(
        Booking,
        id=booking_id,
        member=request.user
    )

    if booking.status not in [
        BookingStatus.PENDING,
        BookingStatus.APPROVED,
    ]:

        messages.warning(
            request,
            "This booking cannot be cancelled."
        )

        return redirect(
            'bookings:my_bookings'
        )

    # Cancellation is allowed only until the booking's scheduled END time.
    now = timezone.localtime()

    if booking.booking_date and booking.end_time:
        booking_end = timezone.make_aware(
            datetime.combine(
                booking.booking_date,
                booking.end_time,
            ),
            timezone.get_current_timezone(),
        )

        if now >= booking_end:
            messages.warning(
                request,
                "This booking can no longer be cancelled because its scheduled time has ended."
            )
            return redirect(
                'bookings:my_bookings'
            )

    if request.method == 'POST':

        form = CancellationForm(
            request.POST,
            instance=booking
        )

        if form.is_valid():

            cancelled = form.save(
                commit=False
            )

            
            cancelled.status = BookingStatus.CANCELLED
            cancelled.save()

            # CHECK IF THE CANCELLED BOOKING WAS ALREADY PAID
            booking_description = (
                f"Facility booking: "
                f"{cancelled.amenity.name} "
                f"on {cancelled.booking_date} "
                f"({cancelled.time_range_display()})"
            )

            paid_booking_due = Due.objects.filter(
                member=cancelled.member,
                due_type=DueType.AMENITY,
                amount=cancelled.total_fee,
                description=booking_description,
                is_paid=True,
            ).exists()

            if paid_booking_due and get_booking_refund_target(cancelled) > 0:
                # Paid booking cancelled: refund is awaiting processing.
                cancelled.deposit_status = 'PENDING'
                cancelled.deposit_return_remarks = (
                    "Booking cancelled. Refund is pending processing."
                )
            else:
                # No paid amount to refund.
                cancelled.deposit_status = 'NOT_REQUIRED'
                cancelled.deposit_return_remarks = ''

            cancelled.save(
                update_fields=[
                    'deposit_status',
                    'deposit_return_remarks',
                ]
            )

                        # ------------------------------------------------------------
                        # REMOVE UNPAID DUE FOR CANCELLED BOOKING
                        # ------------------------------------------------------------

            booking_description = (
                f"Facility booking: "
                f"{booking.amenity.name} "
                f"on "
                f"{booking.booking_date} "
                f"({booking.time_range_display()})"
            )

            unpaid_booking_due = (
                Due.objects
                .filter(
                    member=booking.member,
                    due_type=DueType.AMENITY,
                    description=booking_description,
                    is_paid=False,
                )
                .first()
            )

            if unpaid_booking_due:

                # Cancel any pending PayMongo checkout.
                PayMongoTransaction.objects.filter(
                    due=unpaid_booking_due,
                    member=booking.member,
                    status=PayMongoTransactionStatus.PENDING,
                ).update(
                    status=PayMongoTransactionStatus.CANCELLED
                )

                # Remove the unpaid due because the booking was cancelled.
                unpaid_booking_due.delete()

            # Notify the user
            notify_user(
                booking.member,
                "Booking Cancelled",
                (
                    f"Your booking for {booking.amenity.name} "
                    f"on {booking.booking_date} "
                    f"({booking.time_range_display()}) "
                    f"has been cancelled."
                ),
                "/bookings/my-bookings/",
            )

            # Notify all admins
            notify_admins(
                "Booking Cancelled",
                (
                    f"{booking.member.get_full_name() or booking.member.username} "
                    f"cancelled the booking for "
                    f"{booking.amenity.name} "
                    f"on {booking.booking_date} "
                    f"({booking.time_range_display()})."
                ),
                "/bookings/admin/requests/?category=facility&status=ALL",
            )            
            Activity.objects.create(
                user=request.user,
                activity_type='BOOKING',
                title='Booking Cancelled',
                description=(
                    f'Your booking for {booking.amenity.name} '
                    f'on {booking.booking_date} was cancelled.'
                ),
                status='Cancelled',
            )

            messages.success(
                request,
                f"Your booking for "
                f"'{booking.amenity.name}' "
                f"has been cancelled."
            )

            return redirect(
                'bookings:my_bookings'
            )

    else:

        form = CancellationForm(
            instance=booking
        )

    return render(
        request,
        'bookings/booking_cancel.html',
        {
            'form': form,
            'booking': booking,
        }
    )


# ============================================================
# ADMIN VIEWS
# ============================================================


# ------------------------------------------------------------
# ADMIN — AMENITY LIST
# ------------------------------------------------------------


@admin_required
def admin_amenity_list(request):
    """Admin sees all amenities."""

    amenities = Amenity.objects.all()

    return render(
        request,
        'bookings/admin_amenity_list.html',
        {
            'amenities': amenities,
        }
    )


# ------------------------------------------------------------
# ADMIN — ADD AMENITY
# ------------------------------------------------------------

@xframe_options_sameorigin
@admin_required
def admin_amenity_add(request):
    """Admin adds a new facility."""

    if request.method == 'POST':

        form = AmenityForm(
            request.POST,
            request.FILES
        )

        if form.is_valid():

            amenity = form.save()

            # ------------------------------------------------
            # MODAL MODE
            # Do NOT redirect the iframe to the facility list.
            # Instead, return a success page/message to the
            # parent window.
            # ------------------------------------------------
            if request.GET.get('modal') == '1':
                return render(
                    request,
                    'bookings/admin_amenity_form.html',
                    {
                        'form': AmenityForm(instance=amenity),
                        'form_title': 'Add New Facility',
                        'amenity': amenity,
                        'modal_success': True,
                    }
                )

            messages.success(
                request,
                "Facility added successfully."
            )

            return redirect(
                'bookings:admin_amenity_list'
            )

    else:
        form = AmenityForm()

    return render(
        request,
        'bookings/admin_amenity_form.html',
        {
            'form': form,
            'form_title': 'Add New Facility',
        }
    )
    

# ------------------------------------------------------------
# ADMIN — EDIT AMENITY
# ------------------------------------------------------------


@xframe_options_sameorigin
@admin_required
def admin_amenity_edit(request, amenity_id):
    """Admin edits amenity and manages its blocked schedules."""

    amenity = get_object_or_404(Amenity, id=amenity_id)

    if request.method == 'POST':
        form = AmenityForm(
            request.POST,
            request.FILES,
            instance=amenity
        )

        if form.is_valid():
            amenity = form.save()

            messages.success(
                request,
                f"'{amenity.name}' updated successfully."
            )

            if request.GET.get('modal') == '1':
                return render(
                    request,
                    'bookings/admin_amenity_form.html',
                    {
                        'form': AmenityForm(instance=amenity),
                        'form_title': f'Edit Facility: {amenity.name}',
                        'amenity': amenity,
                        'blocked_form': BlockedScheduleForm(),
                        'blocked_schedules': BlockedSchedule.objects.filter(
                            amenity=amenity
                        ),
                        'modal_success': True,
                    }
                )

            return redirect('bookings:admin_amenity_list')

        else:
            print("AMENITY FORM ERRORS:", form.errors)

    else:
        form = AmenityForm(instance=amenity)

    return render(
        request,
        'bookings/admin_amenity_form.html',
        {
            'form': form,
            'form_title': f'Edit Facility: {amenity.name}',
            'amenity': amenity,
            'blocked_form': BlockedScheduleForm(),
            'blocked_schedules': BlockedSchedule.objects.filter(
                amenity=amenity
            ),
        }
    )


# ------------------------------------------------------------
# ADMIN — ADD BLOCKED SCHEDULE
# ------------------------------------------------------------

@xframe_options_sameorigin
@admin_required
def admin_block_schedule_add(request, amenity_id):
    amenity = get_object_or_404(Amenity, id=amenity_id)

    if request.method == 'POST':
        form = BlockedScheduleForm(request.POST)

        if form.is_valid():
            block = form.save(commit=False)
            block.amenity = amenity

            # Prevent blocking a schedule that conflicts with
            # an existing approved booking.
            approved_bookings = Booking.objects.filter(
                amenity=amenity,
                booking_date__gte=block.start_date,
                booking_date__lte=block.end_date,
                status=BookingStatus.APPROVED,
                start_time__isnull=False,
                end_time__isnull=False,
            )

            conflict = False

            for booking in approved_bookings:
                if block.is_all_day:
                    conflict = True
                    break

                if (
                    block.start_time < booking.end_time
                    and block.end_time > booking.start_time
                ):
                    conflict = True
                    break

            if conflict:
                messages.error(
                    request,
                    'Cannot block this schedule because it conflicts '
                    'with an existing approved booking.'
                )
            else:
                block.save()
                messages.success(
                    request,
                    'Blocked schedule added successfully.'
                )
        else:
            messages.error(
                request,
                'Please check the blocked schedule details.'
            )

    return redirect(
        f"{reverse('bookings:admin_amenity_edit', args=[amenity.id])}?modal=1"
    )

# ------------------------------------------------------------
# ADMIN — DELETE BLOCKED SCHEDULE
# ------------------------------------------------------------

@xframe_options_sameorigin
@admin_required
def admin_block_schedule_delete(request, amenity_id, block_id):
    amenity = get_object_or_404(Amenity, id=amenity_id)
    block = get_object_or_404(
        BlockedSchedule,
        id=block_id,
        amenity=amenity,
    )

    if request.method == 'POST':
        block.delete()
        messages.success(
            request,
            'Blocked schedule deleted successfully.'
        )

    return redirect(
        f"{reverse('bookings:admin_amenity_edit', args=[amenity.id])}?modal=1"
    )
# ------------------------------------------------------------
# ADMIN — DELETE AMENITY
# ------------------------------------------------------------
@xframe_options_sameorigin
@admin_required
def admin_amenity_delete(
    request,
    amenity_id
):
    """Admin deletes amenity."""

    amenity = get_object_or_404(
        Amenity,
        id=amenity_id
    )

    if request.method == 'POST':

        name = amenity.name

        amenity.delete()

        messages.success(
            request,
            f"'{name}' has been deleted."
        )

    return redirect(
        'bookings:admin_amenity_list'
    )


# ============================================================
# ADMIN — BOOKING REQUEST LIST
# ============================================================

@admin_required
def admin_bookings_list(request):
    """Admin views and archives booking requests with status/category filters."""

    # Keep existing automatic booking and PayMongo refund processing.
    auto_cancel_pending_bookings()
    sync_pending_paymongo_booking_refunds()

    viewing_archived = request.GET.get('view') == 'archived'

    # Archive selected eligible bookings. Cancelled/rejected bookings can be
    # archived regardless of booking date; pending/approved bookings only
    # become eligible after their scheduled date/time has passed.
    if request.method == 'POST' and request.POST.get('action') == 'archive_selected':
        selected_ids = request.POST.getlist('booking_ids')
        now = timezone.localtime()
        today = now.date()

        # Never archive Pending bookings or bookings with a refund still pending.
        # Cancelled/rejected bookings are date-independent, while approved bookings
        # are eligible only after their scheduled end time has passed.
        eligible_bookings = Booking.objects.filter(
            is_archived=False,
            id__in=selected_ids,
        ).exclude(
            status=BookingStatus.PENDING,
        ).exclude(
            deposit_status='PENDING',
        ).filter(
            Q(status__in=[BookingStatus.CANCELLED, BookingStatus.REJECTED])
            | Q(booking_date__lt=today)
            | Q(
                booking_date=today,
                end_time__isnull=False,
                end_time__lte=now.time(),
            )
        )
        archived_count = eligible_bookings.update(is_archived=True)
        if archived_count:
            messages.success(request, f'{archived_count} booking(s) archived successfully.')
        else:
            messages.warning(request, 'Pending bookings and bookings with a pending refund cannot be archived. Select an eligible past, cancelled, or rejected booking.')

        return redirect(
            f"{reverse('bookings:admin_bookings_list')}?category={request.GET.get('category', 'ALL')}"
            f"&status={request.GET.get('status', 'PENDING')}&view=active"
        )

    if request.method == 'POST' and request.POST.get('action') == 'restore_selected':
        selected_ids = request.POST.getlist('booking_ids')
        restored_count = Booking.objects.filter(
            is_archived=True,
            id__in=selected_ids,
        ).update(is_archived=False)
        if restored_count:
            messages.success(request, f'{restored_count} booking(s) restored successfully.')
        else:
            messages.warning(request, 'Select at least one archived booking to restore.')

        return redirect(
            f"{reverse('bookings:admin_bookings_list')}?category={request.GET.get('category', 'ALL')}"
            f"&status={request.GET.get('status', 'PENDING')}&view=archived"
        )

    status_filter = request.GET.get('status', 'PENDING')
    category_filter = request.GET.get('category', 'ALL')

    bookings_qs = (
        Booking.objects
        .filter(is_archived=viewing_archived)
        .select_related('member', 'amenity')
        .order_by('-booking_date', '-date_requested')
    )

    if category_filter != 'ALL':
        bookings_qs = bookings_qs.filter(amenity__category=category_filter)

    valid_statuses = {
        BookingStatus.PENDING,
        BookingStatus.APPROVED,
        BookingStatus.REJECTED,
        BookingStatus.CANCELLED,
    }
    if status_filter != 'ALL':
        if status_filter not in valid_statuses:
            status_filter = 'PENDING'
        bookings_qs = bookings_qs.filter(status=status_filter)

    paginator = Paginator(bookings_qs, 10)
    page_obj = paginator.get_page(request.GET.get('page'))

    today = timezone.localdate()
    now_time = timezone.localtime().time()
    for booking in page_obj:
        booking.can_archive = (
            viewing_archived
            or (
                booking.status != BookingStatus.PENDING
                and booking.deposit_status != 'PENDING'
                and (
                    booking.status in [BookingStatus.CANCELLED, BookingStatus.REJECTED]
                    or booking.booking_date < today
                    or (
                        booking.booking_date == today
                        and booking.end_time is not None
                        and booking.end_time <= now_time
                    )
                )
            )
        )
        booking.can_refund = get_booking_refund_target(booking) > Decimal('0.00')

    return render(
        request,
        'bookings/admin_bookings_list.html',
        {
            'bookings': page_obj,
            'page_obj': page_obj,
            'status_choices': [
                (BookingStatus.PENDING, 'Pending Approval'),
                (BookingStatus.APPROVED, 'Approved'),
                (BookingStatus.REJECTED, 'Rejected'),
                (BookingStatus.CANCELLED, 'Cancelled'),
            ],
            'status_filter': status_filter,
            'category_filter': category_filter,
            'viewing_archived': viewing_archived,
            'pending_reschedule_count': RescheduleRequest.objects.filter(
                status=RescheduleStatus.PENDING
            ).count(),
        },
    )


# ============================================================
# ADMIN — APPROVE BOOKING
# ============================================================

@admin_required
def admin_approve_booking(
    request,
    booking_id
):
    """
    Admin approves booking.

    Re-checks conflicts before approval.
    """

    booking = get_object_or_404(
        Booking,
        id=booking_id,
        status=BookingStatus.PENDING
    )

    if request.method == 'POST':

        form = BookingReviewForm(
            request.POST,
            instance=booking
        )

        if form.is_valid():

            # =================================================
            # CHECK IF BOOKING HAS VALID TIME
            # =================================================

            if (
                not booking.start_time
                or
                not booking.end_time
            ):

                messages.error(
                    request,
                    "Cannot approve this booking "
                    "because start time or end time "
                    "is missing."
                )

                return redirect(
                    'bookings:admin_bookings_list'
                )


            # =================================================
            # RE-CHECK CONFLICT
            # =================================================

            conflict = (
                Booking.objects
                .filter(
                    amenity=booking.amenity,
                    booking_date=booking.booking_date,
                    status=BookingStatus.APPROVED,
                    start_time__lt=booking.end_time,
                    end_time__gt=booking.start_time,
                )
                .exclude(
                    id=booking.id
                )
                .exists()
            )


            if conflict:

                messages.error(
                    request,
                    "Cannot approve — "
                    "this time range is already "
                    "approved for another booking."
                )

                return redirect(
                    'bookings:admin_bookings_list'
                )

            
            # CHECK BLOCKED SCHEDULE BEFORE APPROVAL
            blocked_schedules = BlockedSchedule.objects.filter(
                amenity=booking.amenity,
                start_date__lte=booking.booking_date,
                end_date__gte=booking.booking_date,
            )

            for block in blocked_schedules:
                if block.is_all_day or (
                    block.start_time < booking.end_time
                    and block.end_time > booking.start_time
                ):
                    messages.error(
                        request,
                        "Cannot approve this booking because "
                        "the selected date or time is blocked."
                    )
                    return redirect('bookings:admin_bookings_list')

            # =================================================
            # APPROVE
            # =================================================

            approved = form.save(commit=False)
            approved.status = BookingStatus.APPROVED

            now = timezone.now()
            payment_deadline = now + timedelta(hours=24)

            if approved.booking_date and approved.start_time:
                booking_start = timezone.make_aware(
                    datetime.combine(
                        approved.booking_date,
                        approved.start_time,
                    ),
                    timezone.get_current_timezone(),
                )

                latest_deadline = booking_start - timedelta(minutes=1)
                payment_deadline = min(payment_deadline, latest_deadline)

            approved.payment_deadline = (
                payment_deadline if approved.total_fee > 0 else None
            )

            approved.save()
            
            Activity.objects.create(
                user=approved.member,
                activity_type='BOOKING',
                title='Booking Approved',
                description=(
                    f'Your booking for {approved.amenity.name} '
                    f'on {approved.booking_date} was approved.'
                ),
                status='Approved',
            )


            # =================================================
            # CREATE DUE
            # =================================================

            if approved.total_fee > 0:

                Due.objects.get_or_create(

                    member=
                        approved.member,

                    due_type=
                        DueType.AMENITY,

                    description=(
                        f"Facility booking: "
                        f"{approved.amenity.name} "
                        f"on "
                        f"{approved.booking_date} "
                        f"("
                        f"{approved.time_range_display()}"
                        f")"
                    ),

                    defaults={

                        'amount':
                            approved.total_fee,

                        'due_date': approved.payment_deadline.date(),
                    }
                )


            messages.success(
                request,
                (
                    f"Booking by "
                    f"{booking.member.get_full_name() or booking.member.username} "
                    f"for "
                    f"'{booking.amenity.name}' "
                    f"has been approved."
                )
            )


            notify_user(
                booking.member,
                "Booking approved",
                (
                    f"Your booking for "
                    f"{booking.amenity.name} "
                    f"on "
                    f"{booking.booking_date} "
                    f"has been approved."
                ),
                '/bookings/my-bookings/',
            )


    return redirect(
        'bookings:admin_bookings_list'
    )


# ============================================================
# HELPER — PAYMONGO REFUNDED AMOUNT
# ============================================================

_last_paymongo_refund_lookup_error = ""

def get_paymongo_refunded_amount(payment_id, known_refund_id=None):
    '''
    Returns the amount already refunded for this payment.

    PayMongo's current refund-list endpoint is rejecting the filter syntax
    used by the previous implementation. For this application we already
    store the PayMongo refund ID in booking.deposit_return_reference, so the
    safest reconciliation is to retrieve that exact refund instead of using
    the list endpoint.

    If there is no stored refund ID, no previous refund is known by this
    booking, so this returns zero.
    '''
    global _last_paymongo_refund_lookup_error
    _last_paymongo_refund_lookup_error = ""

    if not known_refund_id:
        return Decimal("0.00")

    try:
        response = requests.get(
            f"https://api.paymongo.com/v1/refunds/{known_refund_id}",
            auth=(settings.PAYMONGO_SECRET_KEY, ""),
            timeout=30,
        )

        if response.status_code >= 400:
            try:
                detail = response.json().get("errors", response.text)
            except ValueError:
                detail = response.text
            _last_paymongo_refund_lookup_error = (
                f"PayMongo {response.status_code}: {detail}"
            )
            return None

        data = response.json().get("data", {})
        attributes = data.get("attributes", {})

        refund_payment_id = attributes.get("payment_id")
        if refund_payment_id and refund_payment_id != payment_id:
            _last_paymongo_refund_lookup_error = (
                "The stored PayMongo refund does not belong to this payment."
            )
            return None

        status = attributes.get("status")
        if status in {"pending", "processing", "succeeded"}:
            amount = attributes.get("amount", 0)
            return (Decimal(str(amount)) / Decimal("100")).quantize(
                Decimal("0.01")
            )

        # A failed refund does not consume refundable balance.
        return Decimal("0.00")

    except (requests.RequestException, ValueError, TypeError, ArithmeticError) as exc:
        _last_paymongo_refund_lookup_error = str(exc)
        return None

def get_booking_refund_target(booking):
    """Return the unpaid-refund target based on the booking's paid Due.

    Cancelled + paid bookings: return the recorded amount paid.
    Approved + paid bookings whose scheduled time has ended: return the
    deposit snapshot from booking time (legacy rows fall back to current setting).
    """
    booking_description = (
        f"Facility booking: {booking.amenity.name} "
        f"on {booking.booking_date} ({booking.time_range_display()})"
    )

    # Do not compare against booking.total_fee here: that property uses today's
    # facility rates, which may differ from the amount originally charged.
    paid_due = (
        Due.objects.filter(
            member=booking.member,
            due_type=DueType.AMENITY,
            description=booking_description,
            is_paid=True,
        )
        .order_by('-date_created')
        .first()
    )
    if not paid_due:
        return Decimal('0.00')

    total_paid = Decimal(str(paid_due.amount or 0)).quantize(Decimal('0.01'))
    if total_paid <= 0:
        return Decimal('0.00')

    if booking.status == BookingStatus.CANCELLED:
        return total_paid

    if booking.status != BookingStatus.APPROVED:
        return Decimal('0.00')

    if not booking.booking_date or not booking.end_time:
        return Decimal('0.00')

    now = timezone.localtime()
    booking_end = timezone.make_aware(
        datetime.combine(booking.booking_date, booking.end_time),
        timezone.get_current_timezone(),
    )
    if now < booking_end:
        return Decimal('0.00')

    saved_deposit = getattr(booking, 'security_deposit_amount', None)
    if saved_deposit is None:
        # Legacy bookings did not store a deposit snapshot.
        saved_deposit = booking.amenity.security_deposit

    deposit = Decimal(str(saved_deposit or 0)).quantize(Decimal('0.01'))
    if deposit <= 0:
        return Decimal('0.00')

    return min(deposit, total_paid).quantize(Decimal('0.01'))

# ============================================================
# ADMIN — RETURN DEPOSIT
# ============================================================

# ============================================================
# ADMIN — RETURN DEPOSIT THROUGH PAYMONGO
# ============================================================

@admin_required
def admin_return_deposit(
    request,
    booking_id
):
    """
    Initiates a PayMongo refund for the refundable
    homeowner booking deposit.

    The booking is only marked RETURNED after
    PayMongo sends a successful refund webhook.
    """

    booking = get_object_or_404(
        Booking,
        id=booking_id,
        status__in=[
            BookingStatus.APPROVED,
            BookingStatus.CANCELLED,
        ],
    )
    
    if request.method != 'POST':
        return redirect('bookings:admin_bookings_list')

    
    refund_target = get_booking_refund_target(booking)

    if refund_target <= 0:
        messages.error(
            request,
            "There is no refundable amount for this booking."
        )
        return redirect('bookings:admin_bookings_list')

    # ============================================================
    # FIND THE DUE CREATED FOR THIS BOOKING
    # ============================================================

    due_description = (
        f"Facility booking: "
        f"{booking.amenity.name} "
        f"on "
        f"{booking.booking_date} "
        f"("
        f"{booking.time_range_display()}"
        f")"
    )

    # Match the paid Due by its booking description, not by booking.total_fee.
    # booking.total_fee uses the facility's CURRENT rates, which may have
    # changed since this booking was paid. The refund helper already verifies
    # that a paid Due exists for this booking.
    due = (
        Due.objects
        .filter(
            member=booking.member,
            due_type=DueType.AMENITY,
            description=due_description,
            is_paid=True,
        )
        .order_by('-date_created')
        .first()
    )

    if not due:
        messages.error(
            request,
            "The payment record for this booking could not be found."
        )
        return redirect('bookings:admin_bookings_list')

    # ============================================================
    # CASH PAYMENT: RECORD THE REFUND LOCALLY; DO NOT CALL PAYMONGO
    # ============================================================

    from payments.models import Payment, PaymentStatus

    cash_payment = (
        Payment.objects
        .filter(
            due=due,
            member=booking.member,
            payment_method__iexact='CASH',
            status=PaymentStatus.VERIFIED,
        )
        .order_by('-date_reviewed', '-date_submitted')
        .first()
    )

    if cash_payment:
        # Avoid recording the same refund twice.
        if booking.deposit_return_reference:
            messages.warning(
                request,
                "A refund has already been recorded or initiated for this booking."
            )
            return redirect('bookings:admin_bookings_list')

        refund_amount = refund_target.quantize(Decimal("0.01"))
        now = timezone.now()
        booking.deposit_status = "RETURNED"
        booking.deposit_return_reference = (
            f"CASH-REFUND-BOOKING-{booking.id}-{now:%Y%m%d%H%M%S}"
        )
        booking.deposit_return_method = "CASH"
        booking.deposit_refunded_amount = refund_amount
        booking.deposit_returned_at = now
        booking.deposit_return_remarks = (
            f"Cash refund of PHP {refund_amount:,.2f} recorded by admin."
        )
        booking.save(update_fields=[
            "deposit_status",
            "deposit_return_reference",
            "deposit_return_method",
            "deposit_refunded_amount",
            "deposit_returned_at",
            "deposit_return_remarks",
        ])

        member_name = (
            booking.member.get_full_name() or booking.member.username
        )
        Activity.objects.create(
            user=booking.member,
            activity_type='REFUND',
            title='Booking Deposit Refunded',
            description=(
                f"Your booking deposit of PHP {refund_amount:,.2f} for "
                f"{booking.amenity.name} on {booking.booking_date} "
                f"was recorded as refunded in cash."
            ),
            status='Refunded',
        )
        notify_user(
            booking.member,
            "Cash booking deposit refunded",
            (
                f"Your booking deposit of PHP {refund_amount:,.2f} for "
                f"{booking.amenity.name} on {booking.booking_date} "
                f"has been recorded as refunded in cash."
            ),
            "/bookings/my-bookings/",
        )
        notify_admins(
            "Cash booking deposit refund recorded",
            (
                f"A cash refund of PHP {refund_amount:,.2f} for "
                f"{member_name}'s booking of {booking.amenity.name} "
                f"on {booking.booking_date} was recorded."
            ),
            "/bookings/admin/requests/?category=facility&status=APPROVED",
        )
        messages.success(
            request,
            f"Cash refund recorded successfully for ₱{refund_amount:,.2f}. "
            "Make sure the cash has actually been returned to the member."
        )
        return redirect('bookings:admin_bookings_list')

    # ============================================================
    # FIND THE PAYMONGO TRANSACTION
    # ============================================================

    paymongo_transaction = (
        PayMongoTransaction.objects
        .filter(
            due=due,
            payment_id__isnull=False,
        )
        .order_by('-date_created')
        .first()
    )

    if not paymongo_transaction:
        messages.error(
            request,
            "No PayMongo payment was found for this booking."
        )
        return redirect('bookings:admin_bookings_list')

    if not paymongo_transaction.payment_id:
        messages.error(
            request,
            "The PayMongo payment ID is missing."
        )
        return redirect('bookings:admin_bookings_list')

    # ============================================================
    # RECONCILE PREVIOUS PAYMONGO REFUNDS
    # ============================================================

    already_refunded = get_paymongo_refunded_amount(
        paymongo_transaction.payment_id,
        booking.deposit_return_reference,
    )

    if already_refunded is None:
        messages.error(
            request,
            "PayMongo refund verification failed. "
            f"{_last_paymongo_refund_lookup_error or 'Check PAYMONGO_SECRET_KEY and payment ID.'}"
        )
        return redirect('bookings:admin_bookings_list')

    refund_amount = (
        refund_target - already_refunded
    ).quantize(Decimal("0.01"))

    # PayMongo has already refunded the entire amount this booking
    # is entitled to receive.
    if refund_amount <= 0:
        messages.warning(
            request,
            "The refundable amount has already been fully refunded through PayMongo."
        )
        return redirect('bookings:admin_bookings_list')

    # ============================================================
    # SEND REFUND REQUEST TO PAYMONGO
    # ============================================================

    refund_amount_centavos = int(
        refund_amount * 100
    )

    payload = {
        "data": {
            "attributes": {
                "amount": refund_amount_centavos,
                "payment_id": paymongo_transaction.payment_id,
                "reason": "requested_by_customer",
                "notes": (
                    f"HOA booking refund "
                    f"for booking #{booking.id}"
                ),
            }
        }
    }

    try:
        response = requests.post(
            "https://api.paymongo.com/v1/refunds",
            auth=(
                settings.PAYMONGO_SECRET_KEY,
                ""
            ),
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": (
                    f"booking-refund-{booking.id}-{refund_amount_centavos}"
                ),
            },
            json=payload,
            timeout=30,
        )

        response_data = response.json()

    except requests.RequestException:
        messages.error(
            request,
            "Unable to connect to PayMongo. Please try again."
        )
        return redirect('bookings:admin_bookings_list')

    except ValueError:
        messages.error(
            request,
            "PayMongo returned an invalid response."
        )
        return redirect('bookings:admin_bookings_list')

    # ============================================================
    # HANDLE PAYMONGO ERROR
    # ============================================================

    if response.status_code >= 400:
        error_message = (
            response_data
            .get("errors", [{}])[0]
            .get("detail")
            or
            response_data
            .get("errors", [{}])[0]
            .get("code")
            or
            "PayMongo refund failed."
        )

        messages.error(
            request,
            f"PayMongo refund failed: {error_message}"
        )

        return redirect(
            'bookings:admin_bookings_list'
        )

    # ============================================================
    # SAVE REFUND REFERENCE
    # ============================================================

    refund_data = response_data.get(
        "data",
        {}
    )

    refund_id = refund_data.get("id")

    if not refund_id:
        messages.error(
            request,
            "PayMongo did not return a refund ID."
        )
        return redirect(
            'bookings:admin_bookings_list'
        )

    refund_attributes = refund_data.get(
        "attributes",
        {}
    )

    refund_status = refund_attributes.get(
        "status"
    )
    refund_amount_actual = (
        Decimal(str(refund_attributes.get("amount", 0)))
        / Decimal("100")
    ).quantize(Decimal("0.01"))

    booking.deposit_return_reference = refund_id
    booking.deposit_return_method = "PayMongo"
    booking.deposit_refunded_amount = refund_amount_actual
    booking.deposit_return_remarks = (
        f"PayMongo refund requested for ₱{refund_amount:,.2f}. "
        f"Refund ID: {refund_id}. "
        f"Status: {refund_status or 'pending'}."
    )

    # If PayMongo already reports the refund as succeeded,
    # update the booking immediately. Otherwise the webhook
    # or admin-list sync will change it to RETURNED later.
    if refund_status == "succeeded":

        booking.deposit_status = "RETURNED"
        booking.deposit_returned_at = timezone.now()
        booking.deposit_return_remarks = (
            f"PayMongo refund successful. "
            f"Refund ID: {refund_id}."
        )

        booking.save(
            update_fields=[
                "deposit_return_reference",
                "deposit_return_method",
                "deposit_returned_at",
                "deposit_status",
                "deposit_return_remarks",
            ]
        )

        member_name = (
            booking.member.get_full_name()
            or booking.member.username
        )

        notify_user(
            booking.member,
            "Booking refund successful",
            (
                f"Your refund for {booking.amenity.name} "
                f"on {booking.booking_date} "
                f"has been successfully refunded through PayMongo."
            ),
            "/bookings/my-bookings/",
        )

        notify_admins(
            "Booking refund completed",
            (
                f"{member_name}'s refund for "
                f"{booking.amenity.name} on "
                f"{booking.booking_date} was successfully "
                f"refunded through PayMongo."
            ),
            "/bookings/admin/requests/?category=facility&status=APPROVED",
        )

        messages.success(
            request,
            f"PayMongo refund completed successfully for ₱{refund_amount:,.2f}."
        )

    else:
        # Refund request was submitted but is not yet confirmed.
        booking.deposit_status = "PENDING"

        booking.save(
            update_fields=[
                "deposit_status",
                "deposit_return_reference",
                "deposit_return_method",
                "deposit_refunded_amount",
                "deposit_return_remarks",
            ]
        )
        messages.success(
            request,
            (
                f"PayMongo refund request submitted successfully "
                f"for ₱{refund_amount:,.2f}. "
                f"Waiting for PayMongo confirmation."
            )
        )

    return redirect(
        'bookings:admin_bookings_list'
    )


# ============================================================
# ADMIN — REJECT BOOKING
# ============================================================

@admin_required
def admin_reject_booking(
    request,
    booking_id
):
    """Admin rejects booking."""

    booking = get_object_or_404(
        Booking,
        id=booking_id,
        status=BookingStatus.PENDING
    )
    # Do not allow rejection if the booking has already been paid.
    payment_exists = Due.objects.filter(
        member=booking.member,
        due_type=DueType.AMENITY,
        amount=booking.total_fee,
        description=(
            f"Facility booking: {booking.amenity.name} "
            f"on {booking.booking_date} "
            f"({booking.time_range_display()})"
        ),
        is_paid=True,
    ).exists()

    if payment_exists:
        messages.error(
            request,
            "This booking has already been paid and can no longer be rejected."
        )
        return redirect('bookings:admin_bookings_list')


    if request.method == 'POST':

        form = BookingRejectForm(
            request.POST,
            instance=booking
        )


        if form.is_valid():

            rejected = form.save(
                commit=False
            )

            rejected.status = BookingStatus.REJECTED

            # Rejected bookings with no successful payment
            # must never appear as Pending Refund.
            rejected.deposit_status = 'NOT_REQUIRED'
            rejected.deposit_return_method = ''
            rejected.deposit_return_reference = ''
            rejected.deposit_returned_at = None
            rejected.deposit_return_remarks = ''

            rejected.save()
            
            Activity.objects.create(
                user=rejected.member,
                activity_type='BOOKING',
                title='Booking Rejected',
                description=(
                    f'Your booking for {rejected.amenity.name} '
                    f'on {rejected.booking_date} was rejected.'
                ),
                status='Rejected',
            )

            messages.warning(
                request,
                "Booking request has been rejected."
            )


            notify_user(
                booking.member,
                "Booking rejected",
                (
                    rejected.admin_remarks
                    or
                    f"Your booking for "
                    f"{booking.amenity.name} "
                    f"was rejected."
                ),
                '/bookings/my-bookings/',
            )


    return redirect(
        'bookings:admin_bookings_list'
    )