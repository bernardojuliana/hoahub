from django.db import models
from django.conf import settings
from decimal import Decimal


# --- SECTION: Booking Status Choices ---
# Purpose: Track the lifecycle of a booking request.

class BookingStatus(models.TextChoices):
    PENDING = 'PENDING', 'Pending Approval'
    APPROVED = 'APPROVED', 'Approved'
    REJECTED = 'REJECTED', 'Rejected'
    CANCELLED = 'CANCELLED', 'Cancelled'


# --- SECTION: Amenity Model ---
# Purpose: Represents a bookable HOA facility or equipment item.

class Amenity(models.Model):
    """
    A facility, venue, or equipment owned by the HOA that members can reserve.
    Examples: Clubhouse, Basketball Court, Sound System, Tables & Chairs.
    """

    CATEGORY_CHOICES = [
        ('facility', 'Facility'),
        ('equipment', 'Equipment'),
    ]

    name = models.CharField(
        max_length=100,
        help_text="Name of the amenity (e.g., Clubhouse, Sound System)"
    )

    category = models.CharField(
        max_length=20,
        choices=CATEGORY_CHOICES,
        default='facility',
        help_text="Specify whether this is a facility/venue or equipment item"
    )
    category = models.CharField(
    max_length=20,
    choices=[
        ('facility', 'Facility'),
        ('equipment', 'Equipment'),
    ],
    default='facility',
    help_text="Category of the bookable item"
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

    capacity = models.PositiveIntegerField(
        default=50,
        help_text="Maximum number of people allowed or available quantity"
    )

    rate_member = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0.00,
        help_text="Booking fee for HOA members (PHP). Set to 0 if free."
    )

    hourly_rate = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0.00,
        help_text="Optional per-hour booking fee. Set 0 if not charged hourly."
    )

    security_deposit = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0.00,
        help_text="Refundable deposit required before use, if any."
    )

    free_start_time = models.TimeField(
        null=True,
        blank=True,
        help_text="Optional start time for free-use hours"
    )

    free_end_time = models.TimeField(
        null=True,
        blank=True,
        help_text="Optional end time for free-use hours"
    )

    policies = models.TextField(
        blank=True,
        help_text="Facility or equipment specific guidelines shown before booking"
    )

    rate_non_member = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0.00,
        help_text="Booking fee for non-members (PHP)"
    )

    is_active = models.BooleanField(
        default=True,
        help_text="Uncheck to temporarily disable bookings for this item"
    )

    photo = models.ImageField(
        upload_to='amenities/photos/',
        blank=True,
        null=True
    )

    class Meta:
        ordering = ['name']
        verbose_name_plural = 'Amenities'

    def __str__(self):
        return f"{self.name} ({self.get_category_display()})"


# --- SECTION: Time Slot Choices ---
# Purpose: Define available booking time slots during the day.

class TimeSlot(models.TextChoices):
    MORNING = 'MORNING', 'Morning (6:00 AM – 12:00 PM)'
    AFTERNOON = 'AFTERNOON', 'Afternoon (12:00 PM – 6:00 PM)'
    EVENING = 'EVENING', 'Evening (6:00 PM – 10:00 PM)'
    FULL_DAY = 'FULL_DAY', 'Full Day (6:00 AM – 10:00 PM)'


# --- SECTION: Booking Model ---
# Purpose: A member's reservation of an amenity/equipment for a specific date and time.

class Booking(models.Model):
    """
    A reservation request for an HOA amenity or equipment.
    """

    member = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='bookings'
    )

    amenity = models.ForeignKey(
        Amenity,
        on_delete=models.CASCADE,
        related_name='bookings'
    )

    booking_date = models.DateField(
        help_text="Date of the reservation"
    )

    time_slot = models.CharField(
        max_length=20,
        choices=TimeSlot.choices,
        blank=True,
        help_text="Choose a time slot for your reservation"
    )

    start_time = models.TimeField(
        null=True,
        blank=True,
        help_text="Reservation start time"
    )

    end_time = models.TimeField(
        null=True,
        blank=True,
        help_text="Reservation end time"
    )

    purpose = models.TextField(
        help_text="Purpose of the reservation (e.g., Birthday party, Meeting)"
    )

    number_of_guests = models.PositiveIntegerField(
        default=1,
        help_text="Estimated number of people who will use the amenity"
    )

    status = models.CharField(
        max_length=20,
        choices=BookingStatus.choices,
        default=BookingStatus.PENDING
    )

    admin_remarks = models.TextField(
        blank=True,
        help_text="Admin note for the member about this booking"
    )

    cancellation_reason = models.TextField(
        blank=True,
        help_text="Reason for cancellation"
    )

    date_requested = models.DateTimeField(
        auto_now_add=True
    )

    deposit_status = models.CharField(
        max_length=20,
        choices=[
            ('NOT_REQUIRED', 'Not Required'),
            ('PENDING', 'Pending'),
            ('RETURNED', 'Returned'),
            ('DEDUCTED', 'Deducted'),
            ('FORFEITED', 'Forfeited'),
        ],
        default='NOT_REQUIRED',
        help_text="Refund state for the booking deposit"
    )

    deposit_return_method = models.CharField(
        max_length=50,
        blank=True,
        help_text="How the refundable deposit was returned, e.g. GCash, bank transfer, or cash"
    )

    deposit_return_reference = models.CharField(
        max_length=100,
        blank=True,
        help_text="Reference number or transaction ID for the returned deposit"
    )

    deposit_return_proof = models.FileField(
        upload_to='bookings/deposit_returns/',
        blank=True,
        null=True,
        help_text="Optional proof that the deposit was returned"
    )

    deposit_return_remarks = models.TextField(
        blank=True,
        help_text="Admin note about the deposit return"
    )

    deposit_returned_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the deposit was marked as returned"
    )

    class Meta:
        ordering = ['-booking_date', '-date_requested']

    @property
    def total_fee(self):
        """
        Total amount the user needs to pay for this booking.

        HOMEOWNER = member rate
        TENANT / non-homeowner = non-member rate
        """

        fee = Decimal('0.00')
        free_all = False

        if self.member.role == 'HOMEOWNER':
            base_rate = (
                self.amenity.rate_member
                or Decimal('0.00')
            )
        else:
            base_rate = (
                self.amenity.rate_non_member
                or Decimal('0.00')
            )

        if self.start_time and self.end_time:
            start_minutes = (
                self.start_time.hour * 60
                + self.start_time.minute
            )

            end_minutes = (
                self.end_time.hour * 60
                + self.end_time.minute
            )

            chargeable_minutes = max(
                end_minutes - start_minutes,
                0
            )

            if (
                self.amenity.free_start_time
                and self.amenity.free_end_time
            ):
                free_start = (
                    self.amenity.free_start_time.hour * 60
                    + self.amenity.free_start_time.minute
                )

                free_end = (
                    self.amenity.free_end_time.hour * 60
                    + self.amenity.free_end_time.minute
                )

                free_overlap = max(
                    min(end_minutes, free_end)
                    - max(start_minutes, free_start),
                    0
                )

                chargeable_minutes = max(
                    chargeable_minutes - free_overlap,
                    0
                )

                free_all = chargeable_minutes == 0

            if not free_all:
                fee += base_rate

            if self.amenity.hourly_rate:
                hours = (
                    Decimal(chargeable_minutes)
                    / Decimal('60')
                )

                fee += (
                    self.amenity.hourly_rate
                    * hours
                )

        else:
            fee += base_rate

        return fee + (
            self.amenity.security_deposit
            or Decimal('0.00')
        )

    def time_range_display(self):
        if self.start_time and self.end_time:
            return (
                f"{self.start_time.strftime('%I:%M %p')} - "
                f"{self.end_time.strftime('%I:%M %p')}"
            )

        return self.get_time_slot_display()

    @property
    def booking_fee_amount(self):
        return (
            self.total_fee
            - (
                self.amenity.security_deposit
                or Decimal('0.00')
            )
        )

    @property
    def has_returned_deposit(self):
        return (
            self.deposit_status == 'RETURNED'
            and self.deposit_returned_at is not None
        )

    def __str__(self):
        return (
            f"{self.member.username} — "
            f"{self.amenity.name} "
            f"on {self.booking_date} "
            f"({self.time_slot})"
        )