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
  admin_amenity_list  → manage all amenities
  admin_amenity_add   → add a new amenity
  admin_amenity_edit  → edit an amenity
  admin_amenity_delete→ delete an amenity
  admin_bookings_list → all booking requests with filter
  admin_approve       → approve a booking
  admin_reject        → reject a booking
"""

from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.core.paginator import Paginator
from django.http import JsonResponse
from django.urls import reverse
from django.utils import timezone
from datetime import timedelta

from .models import Amenity, Booking, BookingStatus
from .forms import AmenityForm, BookingForm, CancellationForm, BookingReviewForm, BookingRejectForm, DepositReturnForm
from accounts.models import UserRole
from payments.models import Due, DueType, PaymentSettings
from community.services import notify_admins, notify_user


# --- SECTION: Helper — Admin Access Check ---

def admin_required(view_func):
    """Decorator to restrict a view to ADMIN role users only."""
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('accounts:login')
        if request.user.role != UserRole.ADMIN:
            messages.error(request, "You do not have permission to access that page.")
            return redirect('dashboard:home')
        return view_func(request, *args, **kwargs)
    wrapper.__name__ = view_func.__name__
    return wrapper


# ============================================================
# MEMBER VIEWS
# ============================================================

# --- SECTION: Member — Amenity List ---
# Purpose: Members browse all active amenities available for booking.

@login_required
def amenity_list(request):
    """Shows all active amenities to members."""
    amenities = Amenity.objects.filter(is_active=True)
    return render(request, 'bookings/amenity_list.html', {
        'amenities': amenities,
    })


# --- SECTION: Member — Submit Booking ---
# Purpose: Member submits a booking request for a specific amenity.

@login_required
def booking_submit(request, amenity_id):
    """
    Shows the booking form for a specific amenity and handles submission.

    GET  → Show the form
    POST → Validate (including conflict check) and save the booking request

    Conflict detection is handled in BookingForm.clean().
    """
    amenity = get_object_or_404(Amenity, id=amenity_id, is_active=True)

    if request.method == 'POST':
        form = BookingForm(request.POST, amenity=amenity)

        if form.is_valid():
            booking = form.save(commit=False)
            booking.member  = request.user
            booking.amenity = amenity
            booking.status  = BookingStatus.PENDING
            if amenity.security_deposit > 0:
                booking.deposit_status = 'PENDING'
            booking.save()

            messages.success(
                request,
                f"Your booking request for '{amenity.name}' has been submitted. "
                f"Please wait for admin approval."
            )
            notify_admins(
                "New booking request",
                f"{request.user.get_full_name() or request.user.username} requested {amenity.name} on {booking.booking_date}.",
                '/bookings/admin/requests/',
            )
            return redirect(f"{reverse('bookings:my_bookings')}?payment_for={booking.id}")

    else:
        form = BookingForm(amenity=amenity)

    return render(request, 'bookings/booking_form.html', {
        'form':      form,
        'amenity':   amenity,
        'booked_url': request.build_absolute_uri(
            f"/bookings/book/{amenity.id}/booked-slots/"
        ),
    })


@login_required
def booked_slots(request, amenity_id):
    """Return approved booked ranges for the selected amenity/date."""
    amenity = get_object_or_404(Amenity, id=amenity_id, is_active=True)
    booking_date = request.GET.get('date')
    bookings = Booking.objects.filter(
        amenity=amenity,
        booking_date=booking_date,
        status=BookingStatus.APPROVED,
        start_time__isnull=False,
        end_time__isnull=False,
    ).order_by('start_time')
    return JsonResponse({
        'booked': [
            {
                'start': booking.start_time.strftime('%H:%M'),
                'end': booking.end_time.strftime('%H:%M'),
                'label': booking.time_range_display(),
            }
            for booking in bookings
        ]
    })


# --- SECTION: Member — My Bookings ---
# Purpose: Member views their own booking history and statuses.

@login_required
def my_bookings(request):
    """
    Shows the logged-in member's own bookings.
    IMPORTANT: Only shows bookings belonging to the current user.
    """
    bookings_qs = Booking.objects.filter(member=request.user).select_related('amenity')
    paginator   = Paginator(bookings_qs, 10)
    page_obj    = paginator.get_page(request.GET.get('page'))
    payment_booking = None
    payment_booking_id = request.GET.get('payment_for')

    if payment_booking_id:
        payment_booking = Booking.objects.filter(
            id=payment_booking_id,
            member=request.user,
        ).select_related('amenity').first()

    return render(request, 'bookings/my_bookings.html', {
        'bookings': page_obj,
        'page_obj': page_obj,
        'payment_booking': payment_booking,
        'payment_settings': PaymentSettings.get(),
    })


# --- SECTION: Member — Cancel Booking ---
# Purpose: Member cancels one of their own PENDING or APPROVED bookings.

@login_required
def booking_cancel(request, booking_id):
    """
    Member cancels their own booking.
    Only PENDING or APPROVED bookings can be cancelled.
    IMPORTANT: We verify the booking belongs to the logged-in member.
    """
    booking = get_object_or_404(
        Booking,
        id=booking_id,
        member=request.user  # IMPORTANT: member can only cancel their own bookings
    )

    # Only allow cancelling pending or approved bookings
    if booking.status not in [BookingStatus.PENDING, BookingStatus.APPROVED]:
        messages.warning(request, "This booking cannot be cancelled.")
        return redirect('bookings:my_bookings')

    if request.method == 'POST':
        form = CancellationForm(request.POST, instance=booking)
        if form.is_valid():
            cancelled = form.save(commit=False)
            cancelled.status = BookingStatus.CANCELLED
            cancelled.save()
            messages.success(request, f"Your booking for '{booking.amenity.name}' has been cancelled.")
            return redirect('bookings:my_bookings')
    else:
        form = CancellationForm(instance=booking)

    return render(request, 'bookings/booking_cancel.html', {
        'form':    form,
        'booking': booking,
    })


# ============================================================
# ADMIN VIEWS
# ============================================================

# --- SECTION: Admin — Amenity List ---

@admin_required
def admin_amenity_list(request):
    """Admin sees all amenities (active and inactive)."""
    amenities = Amenity.objects.all()
    return render(request, 'bookings/admin_amenity_list.html', {
        'amenities': amenities,
    })


# --- SECTION: Admin — Add Amenity ---

@admin_required
def admin_amenity_add(request):
    """Admin adds a new bookable amenity."""
    if request.method == 'POST':
        form = AmenityForm(request.POST, request.FILES)
        if form.is_valid():
            form.save()
            messages.success(request, "Amenity added successfully.")
            return redirect('bookings:admin_amenity_list')
    else:
        form = AmenityForm()

    return render(request, 'bookings/admin_amenity_form.html', {
        'form':       form,
        'form_title': 'Add New Amenity',
    })


# --- SECTION: Admin — Edit Amenity ---

@admin_required
def admin_amenity_edit(request, amenity_id):
    """Admin edits an existing amenity."""
    amenity = get_object_or_404(Amenity, id=amenity_id)

    if request.method == 'POST':
        form = AmenityForm(request.POST, request.FILES, instance=amenity)
        if form.is_valid():
            form.save()
            messages.success(request, f"'{amenity.name}' updated successfully.")
            return redirect('bookings:admin_amenity_list')
    else:
        form = AmenityForm(instance=amenity)

    return render(request, 'bookings/admin_amenity_form.html', {
        'form':       form,
        'form_title': f'Edit Amenity: {amenity.name}',
        'amenity':    amenity,
    })


# --- SECTION: Admin — Delete Amenity ---

@admin_required
def admin_amenity_delete(request, amenity_id):
    """Admin deletes an amenity."""
    amenity = get_object_or_404(Amenity, id=amenity_id)
    if request.method == 'POST':
        name = amenity.name
        amenity.delete()
        messages.success(request, f"'{name}' has been deleted.")
    return redirect('bookings:admin_amenity_list')


# --- SECTION: Admin — All Bookings ---
# Purpose: Admin sees all booking requests across all members.

@admin_required
def admin_bookings_list(request):
    """Admin views all bookings filterable by status."""
    status_filter = request.GET.get('status', 'PENDING')
    bookings_qs = Booking.objects.select_related('member', 'amenity')

    if status_filter:
        bookings_qs = bookings_qs.filter(status=status_filter)

    paginator = Paginator(bookings_qs, 10)
    page_obj  = paginator.get_page(request.GET.get('page'))

    return render(request, 'bookings/admin_bookings_list.html', {
        'bookings':       page_obj,
        'page_obj':       page_obj,
        'status_choices': BookingStatus.choices,
        'status_filter':  status_filter,
    })


# --- SECTION: Admin — Approve Booking ---

@admin_required
def admin_approve_booking(request, booking_id):
    """
    Admin approves a booking request.
    Before approving, re-checks for conflicts in case another booking
    was approved for the same slot in the meantime.
    """
    booking = get_object_or_404(Booking, id=booking_id, status=BookingStatus.PENDING)

    if request.method == 'POST':
        form = BookingReviewForm(request.POST, instance=booking)
        if form.is_valid():
            # Re-check for conflicts before approving
            conflict = Booking.objects.filter(
                amenity=booking.amenity,
                booking_date=booking.booking_date,
                status=BookingStatus.APPROVED,
                start_time__lt=booking.end_time,
                end_time__gt=booking.start_time,
            ).exists()

            if conflict:
                messages.error(
                    request,
                    "Cannot approve — this slot was already approved for another booking."
                )
                return redirect('bookings:admin_bookings_list')

            approved = form.save(commit=False)
            approved.status = BookingStatus.APPROVED
            approved.save()

            if approved.total_fee > 0:
                Due.objects.get_or_create(
                    member=approved.member,
                    due_type=DueType.AMENITY,
                    description=f"Amenity booking: {approved.amenity.name} on {approved.booking_date} ({approved.time_range_display()})",
                    defaults={
                        'amount': approved.total_fee,
                        'due_date': timezone.now().date() + timedelta(days=7),
                    }
                )

            messages.success(
                request,
                f"Booking by {booking.member.get_full_name() or booking.member.username} "
                f"for '{booking.amenity.name}' has been approved."
            )
            notify_user(
                booking.member,
                "Booking approved",
                f"Your booking for {booking.amenity.name} on {booking.booking_date} has been approved.",
                '/bookings/my-bookings/',
            )

    return redirect('bookings:admin_bookings_list')


@admin_required
def admin_return_deposit(request, booking_id):
    """Admin marks a facility booking security deposit as returned."""
    booking = get_object_or_404(
        Booking,
        id=booking_id,
        status__in=[BookingStatus.APPROVED, BookingStatus.CANCELLED],
        deposit_status='PENDING',
    )

    if request.method == 'POST':
        form = DepositReturnForm(request.POST, request.FILES, instance=booking)
        if form.is_valid():
            returned_booking = form.save(commit=False)
            returned_booking.deposit_status = 'RETURNED'
            returned_booking.deposit_returned_at = timezone.now()
            returned_booking.save()
            messages.success(request, "Booking deposit return details saved.")
            notify_user(
                booking.member,
                "Booking deposit returned",
                f"Your deposit for {booking.amenity.name} was returned via {returned_booking.deposit_return_method}.",
                '/bookings/my-bookings/',
            )
        else:
            messages.error(request, "Please provide a return method and valid proof file.")

    return redirect('bookings:admin_bookings_list')


# --- SECTION: Admin — Reject Booking ---

@admin_required
def admin_reject_booking(request, booking_id):
    """Admin rejects a booking request."""
    booking = get_object_or_404(Booking, id=booking_id, status=BookingStatus.PENDING)

    if request.method == 'POST':
        form = BookingRejectForm(request.POST, instance=booking)
        if form.is_valid():
            rejected = form.save(commit=False)
            rejected.status = BookingStatus.REJECTED
            rejected.save()
            messages.warning(request, "Booking request has been rejected.")
            notify_user(
                booking.member,
                "Booking rejected",
                rejected.admin_remarks or f"Your booking for {booking.amenity.name} was rejected.",
                '/bookings/my-bookings/',
            )

    return redirect('bookings:admin_bookings_list')
