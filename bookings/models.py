"""
FILE: bookings/models.py
WHAT IT IS: Database models for the bookings app
WHAT IT DOES: Defines Amenity and Booking models for HOA facility reservations
WHY IT EXISTS: Members need to reserve HOA amenities (clubhouse, pool, courts, etc.)
               and the system needs to prevent double-booking of the same slot.

Two models:
  Amenity → A facility owned by the HOA that can be reserved (clubhouse, basketball court)
  Booking → A member's reservation of an amenity for a specific date and time slot
"""

from django.db import models
from django.conf import settings


# --- SECTION: Booking Status Choices ---
# Purpose: Track the lifecycle of a booking request.

class BookingStatus(models.TextChoices):
    PENDING   = 'PENDING',   'Pending Approval'  # Submitted, awaiting admin review
    APPROVED  = 'APPROVED',  'Approved'           # Admin confirmed the reservation
    REJECTED  = 'REJECTED',  'Rejected'           # Admin rejected the request
    CANCELLED = 'CANCELLED', 'Cancelled'          # Member or admin cancelled it


# --- SECTION: Amenity Model ---
# Purpose: Represents a bookable HOA facility.

class Amenity(models.Model):
    """
    A facility or venue owned by the HOA that members can reserve.
    Examples: Clubhouse, Basketball Court, Swimming Pool, Function Hall.
    """

    name = models.CharField(
        max_length=100,
        help_text="Name of the amenity (e.g., Clubhouse, Basketball Court)"
    )

    location = models.CharField(
        max_length=255,
        blank=True,
        help_text="Where it is located within the subdivision"
    )

    description = models.TextField(
        blank=True,
        help_text="Description of the amenity and its features"
    )

    # Maximum number of people it can hold
    capacity = models.PositiveIntegerField(
        default=50,
        help_text="Maximum number of people allowed at once"
    )

    # Booking fee for HOA members
    rate_member = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0.00,
        help_text="Booking fee for HOA members (PHP). Set to 0 if free."
    )

    # Booking fee for non-members (guests)
    rate_non_member = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0.00,
        help_text="Booking fee for non-members (PHP)"
    )

    # Whether this amenity is currently accepting reservations
    is_active = models.BooleanField(
        default=True,
        help_text="Uncheck to temporarily disable bookings for this amenity"
    )

    # Optional photo
    photo = models.ImageField(
        upload_to='amenities/photos/',
        blank=True,
        null=True
    )

    class Meta:
        ordering = ['name']
        verbose_name_plural = 'Amenities'

    def __str__(self):
        return self.name


# --- SECTION: Time Slot Choices ---
# Purpose: Define available booking time slots during the day.

class TimeSlot(models.TextChoices):
    MORNING   = 'MORNING',   'Morning (6:00 AM – 12:00 PM)'
    AFTERNOON = 'AFTERNOON', 'Afternoon (12:00 PM – 6:00 PM)'
    EVENING   = 'EVENING',   'Evening (6:00 PM – 10:00 PM)'
    FULL_DAY  = 'FULL_DAY',  'Full Day (6:00 AM – 10:00 PM)'


# --- SECTION: Booking Model ---
# Purpose: A member's reservation of an amenity for a specific date and time slot.

class Booking(models.Model):
    """
    A reservation request for an HOA amenity.

    Lifecycle:
      Member submits request → PENDING
      Admin approves         → APPROVED
      Admin rejects          → REJECTED
      Member/Admin cancels   → CANCELLED

    Conflict detection: The system checks if the same amenity is already
    APPROVED for the same date and time slot before allowing a new booking.
    """

    # Who is making the reservation
    member = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='bookings'
    )

    # Which amenity they want to reserve
    amenity = models.ForeignKey(
        Amenity,
        on_delete=models.CASCADE,
        related_name='bookings'
    )

    # The date of the reservation
    booking_date = models.DateField(
        help_text="Date of the reservation"
    )

    # Which part of the day
    time_slot = models.CharField(
        max_length=20,
        choices=TimeSlot.choices,
        help_text="Choose a time slot for your reservation"
    )

    # Why they need it (required for admin to evaluate)
    purpose = models.TextField(
        help_text="Purpose of the reservation (e.g., Birthday party, Meeting)"
    )

    # Estimated number of attendees
    number_of_guests = models.PositiveIntegerField(
        default=1,
        help_text="Estimated number of people who will use the amenity"
    )

    # Current booking status
    status = models.CharField(
        max_length=20,
        choices=BookingStatus.choices,
        default=BookingStatus.PENDING
    )

    # Admin remarks when approving or rejecting
    admin_remarks = models.TextField(
        blank=True,
        help_text="Admin note for the member about this booking"
    )

    # Cancellation reason (filled when cancelling)
    cancellation_reason = models.TextField(
        blank=True,
        help_text="Reason for cancellation"
    )

    # When the booking was submitted
    date_requested = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-booking_date', '-date_requested']

    @property
    def total_fee(self):
        """Total amount the member needs to pay for this booking."""
        return self.amenity.rate_member

    def __str__(self):
        return f"{self.member.username} — {self.amenity.name} on {self.booking_date} ({self.time_slot})"
