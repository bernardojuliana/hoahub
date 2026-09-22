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
from django.shortcuts import (
    render,
    redirect,
    get_object_or_404,
)

from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.core.paginator import Paginator
from django.http import JsonResponse
from django.urls import reverse
from django.utils import timezone

from datetime import datetime, timedelta

from .models import (
    Amenity,
    Booking,
    BookingStatus,
)

from .forms import (
    AmenityForm,
    BookingForm,
    CancellationForm,
    BookingReviewForm,
    BookingRejectForm,
)

from accounts.models import UserRole


import requests
from payments.models import (
    Due,
    DueType,
    PayMongoTransaction,

)

from community.services import (
    notify_admins,
    notify_user,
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

    # ============================================================
    # 1. CANCEL PENDING BOOKINGS WITH PAST DATES
    # ============================================================

    past_bookings = (
        Booking.objects
        .filter(
            booking_date__lt=today,
            status=BookingStatus.PENDING
        )
        .select_related('member', 'amenity')
    )

    for booking in past_bookings:

        booking.status = BookingStatus.CANCELLED
        booking.save(update_fields=['status'])

        notify_user(
            booking.member,
            "Booking automatically cancelled",
            (
                f"Your booking for {booking.amenity.name} "
                f"on {booking.booking_date} was automatically "
                f"cancelled because the booking date has already passed."
            ),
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
# ============================================================
# HELPER — CHECK WHETHER BOOKING HAS ALREADY STARTED
# ============================================================

def booking_is_before_start(booking):
    """Return True only when the booking has not started yet."""
    if not booking.booking_date or not booking.start_time:
        return False

    today = timezone.localdate()

    if booking.booking_date > today:
        return True

    if booking.booking_date < today:
        return False

    # Same day: compare against the current local time.
    return timezone.localtime().time() < booking.start_time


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

    return render(
        request,
        'bookings/amenity_list.html',
        {
            'amenities': amenities,
            'current_type': item_type,
        }
    )

# ------------------------------------------------------------
# MEMBER — SUBMIT BOOKING
# ------------------------------------------------------------

@login_required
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

                # The security deposit becomes PENDING only after
                # the booking has actually been paid.
                # A newly submitted/unpaid booking must not show
                # "Pending Return".
                booking.deposit_status = 'NOT_REQUIRED'
                booking.save()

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

                return redirect(
                    f"{reverse('bookings:my_bookings')}"
                    f"?payment_for={booking.id}"
                )

    else:

        form = BookingForm(
            amenity=amenity
        )

    return render(
        request,
        'bookings/booking_form.html',
        {
            'form': form,
            'amenity': amenity,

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

@login_required
def my_bookings(request):
    """
    Shows logged-in member's booking history.
    """

    auto_cancel_pending_bookings()
    
    bookings_qs = (
        Booking.objects
        .filter(
            member=request.user
        )
        .select_related(
            'amenity'
        )
    )

    paginator = Paginator(
        bookings_qs,
        10
    )

    page_obj = paginator.get_page(
        request.GET.get('page')
    )

    # ============================================================
    # FIND UNPAID APPROVED BOOKINGS
    # ============================================================
    #
    # An approved booking gets a Due record. The member should still
    # be able to pay even when the page is opened without
    # ?payment_for=<booking_id>.
    #
    # We also build unpaid_booking_ids so the table can show a
    # Pay button directly beside every approved/unpaid booking.

    payment_booking = None
    payment_due = None
    unpaid_booking_ids = set()

    approved_bookings = (
        bookings_qs
        .filter(status=BookingStatus.APPROVED)
        .select_related('amenity')
    )

    unpaid_dues = (
        Due.objects
        .filter(
            member=request.user,
            due_type=DueType.AMENITY,
            is_paid=False,
        )
        .order_by('-date_created')
    )

    for approved_booking in approved_bookings:
        if approved_booking.total_fee <= 0:
            continue

        expected_description = (
            f"Amenity booking: "
            f"{approved_booking.amenity.name} "
            f"on "
            f"{approved_booking.booking_date} "
            f"("
            f"{approved_booking.time_range_display()}"
            f")"
        )

        matching_due = (
            unpaid_dues
            .filter(
                amount=approved_booking.total_fee,
                description=expected_description,
            )
            .first()
        )

        if matching_due:
            unpaid_booking_ids.add(approved_booking.id)

            # If the member explicitly selected a booking, use it.
            if str(approved_booking.id) == request.GET.get('payment_for'):
                payment_booking = approved_booking
                payment_due = matching_due

    # If there is no explicit payment_for, automatically show the
    # first approved booking that still has an unpaid Due.
    if not payment_booking:
        for approved_booking in approved_bookings:
            if approved_booking.id not in unpaid_booking_ids:
                continue

            expected_description = (
                f"Amenity booking: "
                f"{approved_booking.amenity.name} "
                f"on "
                f"{approved_booking.booking_date} "
                f"("
                f"{approved_booking.time_range_display()}"
                f")"
            )

            payment_due = (
                unpaid_dues
                .filter(
                    amount=approved_booking.total_fee,
                    description=expected_description,
                )
                .first()
            )

            if payment_due:
                payment_booking = approved_booking
                break

    return render(
        request,
        'bookings/my_bookings.html',
        {
            'bookings': page_obj,
            'page_obj': page_obj,
            'payment_booking': payment_booking,
            'payment_due': payment_due,
            'unpaid_booking_ids': unpaid_booking_ids,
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

    # Only pending and approved bookings can be cancelled.
    # Compare the stored database value directly so an approved
    # booking is not incorrectly rejected because of enum/string handling.
    booking_status = str(booking.status).upper()

    allowed_statuses = {
        str(BookingStatus.PENDING).upper(),
        str(BookingStatus.APPROVED).upper(),
        getattr(BookingStatus.PENDING, 'value', str(BookingStatus.PENDING)).upper(),
        getattr(BookingStatus.APPROVED, 'value', str(BookingStatus.APPROVED)).upper(),
    }

    if booking_status not in allowed_statuses:

        messages.warning(
            request,
            "This booking cannot be cancelled."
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

            cancelled.status = (
                BookingStatus.CANCELLED
            )

            cancelled.save()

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

@admin_required
def admin_amenity_add(request):
    """Admin adds a new amenity."""

    if request.method == 'POST':

        form = AmenityForm(
            request.POST,
            request.FILES
        )

        if form.is_valid():

            form.save()

            messages.success(
                request,
                "Amenity added successfully."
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
            'form_title': 'Add New Amenity',
        }
    )


# ------------------------------------------------------------
# ADMIN — EDIT AMENITY
# ------------------------------------------------------------

@admin_required
def admin_amenity_edit(
    request,
    amenity_id
):
    """Admin edits amenity."""

    amenity = get_object_or_404(
        Amenity,
        id=amenity_id
    )

    if request.method == 'POST':

        form = AmenityForm(
            request.POST,
            request.FILES,
            instance=amenity
        )

        if form.is_valid():

            form.save()

            messages.success(
                request,
                f"'{amenity.name}' "
                f"updated successfully."
            )

            return redirect(
                'bookings:admin_amenity_list'
            )

    else:

        form = AmenityForm(
            instance=amenity
        )

    return render(
        request,
        'bookings/admin_amenity_form.html',
        {
            'form':
                form,

            'form_title':
                f'Edit Amenity: '
                f'{amenity.name}',

            'amenity':
                amenity,
        }
    )


# ------------------------------------------------------------
# ADMIN — DELETE AMENITY
# ------------------------------------------------------------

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
    """
    Admin views all booking requests.

    Supported filters:
      Status: PENDING, APPROVED, REJECTED, CANCELLED, ALL (Default = PENDING)
      Category: facility, equipment (Default = facility)
    """

    # Automatically cancel any pending bookings that have past dates
    auto_cancel_pending_bookings()

    # Get status and category filters from query parameters
    status_filter = request.GET.get('status', 'PENDING')
    category_filter = request.GET.get('category', 'facility')

    # Query all bookings with optimization
    bookings_qs = (
        Booking.objects
        .select_related(
            'member',
            'amenity'
        )
        .order_by(
            '-booking_date',
            '-date_requested'
        )
    )

    # Filter by amenity category
    if category_filter:
        bookings_qs = bookings_qs.filter(amenity__category=category_filter)

    # Filter by booking status
    valid_statuses = {
        BookingStatus.PENDING,
        BookingStatus.APPROVED,
        BookingStatus.REJECTED,
        BookingStatus.CANCELLED,
    }

    if status_filter != 'ALL':

        # Protect against invalid status values
        if status_filter not in valid_statuses:
            status_filter = 'PENDING'

        bookings_qs = bookings_qs.filter(
            status=status_filter
        )

    # Apply pagination
    paginator = Paginator(
        bookings_qs,
        10
    )

    page_obj = paginator.get_page(
        request.GET.get('page')
    )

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
        }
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


            # =================================================
            # APPROVE
            # =================================================

            approved = form.save(
                commit=False
            )

            approved.status = (
                BookingStatus.APPROVED
            )

            # Approval does not mean the booking has been paid.
            # Keep the deposit as NOT_REQUIRED until the PayMongo
            # payment is actually completed. The payment webhook
            # should change it to PENDING after successful payment.
            approved.deposit_status = 'NOT_REQUIRED'

            approved.save()


            # =================================================
            # CREATE DUE
            # =================================================

            if approved.total_fee > 0:

                # =================================================
                # CREATE/REUSE THE UNPAID DUE FOR THIS BOOKING
                # =================================================
                # Do NOT rely on get_or_create() alone here.
                # If an old matching Due is already PAID, get_or_create()
                # would return that paid record and would NOT create a
                # new unpaid Due. The approved booking would then disappear
                # from My Payments because My Payments only shows
                # is_paid=False dues.

                due_description = (
                    f"Amenity booking: "
                    f"{approved.amenity.name} "
                    f"on "
                    f"{approved.booking_date} "
                    f"("
                    f"{approved.time_range_display()}"
                    f")"
                )

                existing_unpaid_due = (
                    Due.objects
                    .filter(
                        member=approved.member,
                        due_type=DueType.AMENITY,
                        amount=approved.total_fee,
                        description=due_description,
                        is_paid=False,
                    )
                    .order_by('-date_created')
                    .first()
                )

                if not existing_unpaid_due:
                    Due.objects.create(
                        member=approved.member,
                        due_type=DueType.AMENITY,
                        amount=approved.total_fee,
                        description=due_description,
                        due_date=(
                            timezone.now().date()
                            + timedelta(days=7)
                        ),
                        is_paid=False,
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
    Refund a booking through PayMongo.

    REFUND RULE:
    1. Booking has NOT started yet:
       Refund the FULL amount actually paid for the booking.
    2. Booking has ALREADY started/been used:
       Refund the SECURITY DEPOSIT ONLY.

    The booking is marked as RETURNED only after PayMongo
    confirms the refund through the webhook.
    """

    booking = get_object_or_404(
        Booking,
        id=booking_id,
        status__in=[
            BookingStatus.APPROVED,
            BookingStatus.CANCELLED,
        ],
        deposit_status='PENDING',
    )

    if request.method != 'POST':
        return redirect('bookings:admin_bookings_list')

    # A cancelled booking before its start time gets a FULL refund.
    # An already-used booking gets SECURITY DEPOSIT ONLY.
    before_start = booking_is_before_start(booking)

    if before_start:
        if booking.status != BookingStatus.CANCELLED:
            messages.error(
                request,
                "Cancel the booking first before issuing a full refund."
            )
            return redirect('bookings:admin_bookings_list')

    refund_amount = (
        booking.total_fee
        if before_start
        else (booking.amenity.security_deposit or 0)
    )

    if refund_amount <= 0:
        messages.error(
            request,
            "There is no refundable amount for this booking."
        )
        return redirect('bookings:admin_bookings_list')

    # ============================================================
    # FIND THE DUE CREATED FOR THIS BOOKING
    # ============================================================

    due_description = (
        f"Amenity booking: "
        f"{booking.amenity.name} "
        f"on "
        f"{booking.booking_date} "
        f"("
        f"{booking.time_range_display()}"
        f")"
    )

    due = (
        Due.objects
        .filter(
            member=booking.member,
            due_type=DueType.AMENITY,
            amount=booking.total_fee,
            description=due_description,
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
    # FIND THE PAYMONGO TRANSACTION
    # ============================================================

    paymongo_transaction = (
        PayMongoTransaction.objects
        .filter(
            due=due,
            payment_id__isnull=False,
            status='PAID',
        )
        .order_by('-date_created')
        .first()
    )

    if not paymongo_transaction:
        messages.error(
            request,
            "No completed PayMongo payment was found for this booking."
        )
        return redirect('bookings:admin_bookings_list')

    if not paymongo_transaction.payment_id:
        messages.error(
            request,
            "The PayMongo payment ID is missing."
        )
        return redirect('bookings:admin_bookings_list')

    # ============================================================
    # PREVENT DUPLICATE REFUND REQUESTS
    # ============================================================

    if booking.deposit_return_reference:
        messages.warning(
            request,
            "A PayMongo refund has already been requested for this booking."
        )
        return redirect('bookings:admin_bookings_list')

    # Never refund more than the amount actually paid.
    if refund_amount > paymongo_transaction.amount:
        messages.error(
            request,
            "The calculated refund is greater than the original payment."
        )
        return redirect('bookings:admin_bookings_list')

    # ============================================================
    # SEND REFUND REQUEST TO PAYMONGO
    # ============================================================

    refund_amount_centavos = int(refund_amount * 100)

    refund_type = (
        "full booking refund"
        if before_start
        else "security deposit refund"
    )

    payload = {
        "data": {
            "attributes": {
                "amount": refund_amount_centavos,
                "payment_id": paymongo_transaction.payment_id,
                "reason": "requested_by_customer",
                "notes": (
                    f"HOA {refund_type} "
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

        return redirect('bookings:admin_bookings_list')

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
        return redirect('bookings:admin_bookings_list')

    refund_attributes = refund_data.get(
        "attributes",
        {}
    )

    refund_status = refund_attributes.get(
        "status"
    )

    booking.deposit_return_reference = refund_id
    booking.deposit_return_method = "PayMongo"
    booking.deposit_return_remarks = (
        f"PayMongo {refund_type} requested. "
        f"Refund ID: {refund_id}. "
        f"Refund amount: PHP {refund_amount:,.2f}. "
        f"Status: {refund_status or 'pending'}."
    )

    # Do NOT mark RETURNED here.
    # The webhook marks it returned only after PayMongo succeeds.

    booking.save(
        update_fields=[
            "deposit_return_reference",
            "deposit_return_method",
            "deposit_return_remarks",
        ]
    )

    messages.success(
        request,
        (
            f"PayMongo {refund_type} request submitted "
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


    if request.method == 'POST':

        form = BookingRejectForm(
            request.POST,
            instance=booking
        )


        if form.is_valid():

            rejected = form.save(
                commit=False
            )

            rejected.status = (
                BookingStatus.REJECTED
            )

            rejected.save()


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