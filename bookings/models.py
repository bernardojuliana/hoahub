from django.db import models
from django.conf import settings
from decimal import Decimal


# ============================================================
# BOOKING STATUS
# ============================================================

class BookingStatus(models.TextChoices):
    PENDING = 'PENDING', 'Pending Approval'
    APPROVED = 'APPROVED', 'Approved'
    REJECTED = 'REJECTED', 'Rejected'
    CANCELLED = 'CANCELLED', 'Cancelled'


# ============================================================
# AMENITY MODEL
# ============================================================
# Facilities that can be booked through the Booking system.
# Borrowable assets such as Chair, Table, and Tent are handled
# by the Assets app instead.

class Amenity(models.Model):
    """
    Represents a bookable HOA facility.

    Examples:
    - Clubhouse
    - Basketball Court
    - Function Room

    Borrowable assets such as Chair, Table, and Tent should
    NOT be stored as Amenities. They are handled by the Assets
    and BorrowRequest models.
    """

    CATEGORY_CHOICES = [
        ('facility', 'Facility'),
    ]

    name = models.CharField(
        max_length=100,
        help_text="Name of the facility (e.g., Clubhouse, Basketball Court)"
    )

    category = models.CharField(
        max_length=20,
        choices=CATEGORY_CHOICES,
        default='facility',
        help_text="Category of the bookable facility"
    )

    location = models.CharField(
        max_length=255,
        blank=True,
        help_text="Where it is located within the subdivision"
    )

    description = models.TextField(
        blank=True,
        help_text="Description of the facility and its features"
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
    available_from = models.TimeField(
    null=True,
    blank=True,
    help_text="Earliest time the facility can be booked"
)

    available_until = models.TimeField(
        null=True,
        blank=True,
        help_text="Latest time the facility can be booked"
    )

    policies = models.TextField(
        blank=True,
        help_text="Facility specific guidelines shown before booking"
    )

    rate_non_member = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0.00,
        help_text="Booking fee for non-members (PHP)"
    )

    is_active = models.BooleanField(
        default=True,
        help_text="Uncheck to temporarily disable bookings for this facility"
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


# ============================================================
# TIME SLOT CHOICES
# ============================================================

class TimeSlot(models.TextChoices):
    MORNING = 'MORNING', 'Morning (6:00 AM – 12:00 PM)'
    AFTERNOON = 'AFTERNOON', 'Afternoon (12:00 PM – 6:00 PM)'
    EVENING = 'EVENING', 'Evening (6:00 PM – 10:00 PM)'
    FULL_DAY = 'FULL_DAY', 'Full Day (6:00 AM – 10:00 PM)'


# ============================================================
# BOOKING MODEL
# ============================================================

class Booking(models.Model):
    """
    A member's reservation request for an HOA facility.

    Chair, Table, Tent, and other borrowable assets are NOT
    handled by this model. They use the Assets app instead.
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

    # Number of guests remains available.
    # There is NO maximum capacity restriction.
    number_of_guests = models.PositiveIntegerField(
        default=1,
        help_text="Estimated number of people who will use the facility"
    )

    status = models.CharField(
        max_length=20,
        choices=BookingStatus.choices,
        default=BookingStatus.PENDING
    )
    
    payment_deadline = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Deadline for paying an approved booking"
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

    is_archived = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Whether this booking is hidden from the active My Bookings list."
    )

    # Snapshot the refundable deposit required when this booking was created.
    # Nullable for legacy bookings; refund logic falls back to the current amenity setting.
    security_deposit_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Security deposit amount captured when the booking was submitted.",
    )

    deposit_status = models.CharField(
        max_length=20,
        choices=[
            ('NOT_REQUIRED', 'Not Required'),
            ('HELD', 'Deposit Required'),
            ('PENDING', 'Pending Refund'),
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
    deposit_refunded_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Actual refund amount reported by PayMongo (PHP)."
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

    # ========================================================
    # TOTAL FEE
    # ========================================================

    @property
    def total_fee(self):
        """
        Total amount the user needs to pay for this booking.

        HOMEOWNER = member rate
        TENANT / non-homeowner = non-member rate

        The security deposit is added separately to the
        booking fee.
        """

        fee = Decimal('0.00')
        free_all = False

        # ----------------------------------------------------
        # MEMBER / NON-MEMBER RATE
        # ----------------------------------------------------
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

        # ----------------------------------------------------
        # TIME-BASED CALCULATION
        # ----------------------------------------------------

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

            # ------------------------------------------------
            # FREE USE PERIOD
            # ------------------------------------------------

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

            # ------------------------------------------------
            # BASE BOOKING RATE
            # ------------------------------------------------

            if not free_all:
                fee += base_rate

            # ------------------------------------------------
            # HOURLY RATE
            # ------------------------------------------------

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

        
        # ----------------------------------------------------
        # SECURITY DEPOSIT
        # ----------------------------------------------------

        # Both HOMEOWNER and TENANT pay the security deposit.
        deposit = (
            self.amenity.security_deposit
            or Decimal('0.00')
        )

        return fee + deposit
            
    # ========================================================
    # TIME RANGE DISPLAY
    # ========================================================

    def time_range_display(self):

        if self.start_time and self.end_time:
            return (
                f"{self.start_time.strftime('%I:%M %p')} - "
                f"{self.end_time.strftime('%I:%M %p')}"
            )

        return self.get_time_slot_display()

    # ========================================================
    # BOOKING FEE ONLY
    # ========================================================

    @property
    def booking_fee_amount(self):
        # Both HOMEOWNER and TENANT pay the security deposit.
        deposit = (
            self.amenity.security_deposit
            or Decimal('0.00')
        )

        return self.total_fee - deposit
    # ========================================================
    # RETURNED DEPOSIT
    # ========================================================

    @property
    def has_returned_deposit(self):
        return (
            self.deposit_status == 'RETURNED'
            and self.deposit_returned_at is not None
        )

    # ========================================================
    # STRING REPRESENTATION
    # ========================================================

    def __str__(self):
        return (
            f"{self.member.username} — "
            f"{self.amenity.name} "
            f"on {self.booking_date} "
            f"({self.time_slot})"
        )

class BlockedSchedule(models.Model):
    amenity = models.ForeignKey(
        Amenity,
        on_delete=models.CASCADE,
        related_name='blocked_schedules'
    )
    start_date = models.DateField()
    end_date = models.DateField()
    start_time = models.TimeField(null=True, blank=True)
    end_time = models.TimeField(null=True, blank=True)
    reason = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def is_all_day(self):
        return self.start_time is None and self.end_time is None

    class Meta:
        ordering = ['start_date', 'start_time']

    def __str__(self):
        return f"{self.amenity.name} — {self.start_date}"



# ============================================================
# RESCHEDULE REQUESTS
# ============================================================
# A member asks to move an existing booking to a new date/time.
# The booking itself is NOT changed until an admin approves the request.

class RescheduleStatus(models.TextChoices):
    PENDING = 'PENDING', 'Pending'
    APPROVED = 'APPROVED', 'Approved'
    REJECTED = 'REJECTED', 'Rejected'
    CANCELLED = 'CANCELLED', 'Cancelled by member'
    EXPIRED = 'EXPIRED', 'Expired'


class RescheduleRequest(models.Model):
    """
    One request to move a booking to a new date/time.

    The original_* fields are a snapshot of the booking when the request
    was made, so the history stays readable after the booking moves.
    """

    booking = models.ForeignKey(
        Booking,
        on_delete=models.CASCADE,
        related_name='reschedule_requests'
    )

    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='reschedule_requests'
    )

    original_date = models.DateField()
    original_start_time = models.TimeField(null=True, blank=True)
    original_end_time = models.TimeField(null=True, blank=True)

    requested_date = models.DateField(
        help_text="New date for the reservation"
    )
    requested_start_time = models.TimeField()
    requested_end_time = models.TimeField()

    reason = models.TextField(
        blank=True,
        help_text="Why the member needs to reschedule"
    )

    status = models.CharField(
        max_length=20,
        choices=RescheduleStatus.choices,
        default=RescheduleStatus.PENDING,
        db_index=True,
    )

    admin_remarks = models.TextField(
        blank=True,
        help_text="Admin note shown to the member (required when rejecting)"
    )

    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_reschedules'
    )

    reviewed_at = models.DateTimeField(null=True, blank=True)

    date_requested = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date_requested']
        # NOTE: "only one pending request per booking" is enforced in code
        # (reschedule_request locks the booking row inside a transaction).
        # A conditional UniqueConstraint is not used because MySQL does not
        # support partial unique indexes.

    @property
    def original_time_display(self):
        if self.original_start_time and self.original_end_time:
            return (
                f"{self.original_start_time.strftime('%I:%M %p')} - "
                f"{self.original_end_time.strftime('%I:%M %p')}"
            )
        return ''

    @property
    def requested_time_display(self):
        return (
            f"{self.requested_start_time.strftime('%I:%M %p')} - "
            f"{self.requested_end_time.strftime('%I:%M %p')}"
        )

    def __str__(self):
        return (
            f"Reschedule #{self.pk} for booking {self.booking_id} "
            f"({self.get_status_display()})"
        )