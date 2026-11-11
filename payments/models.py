"""
FILE: payments/models.py
WHAT IT IS: Database models for the payments app
WHAT IT DOES: Defines Due and Payment models for HOA billing and payment tracking
WHY IT EXISTS: The HOA needs to track what each member owes and whether they've paid.

Two models:
  Due     → What the admin says a member owes (monthly dues, amenity fees, etc.)
  Payment → A member's submitted proof of payment for a specific due
"""

from django.db import models
from django.conf import settings
from django.utils import timezone
from django.core.validators import MinValueValidator, MaxValueValidator



# --- SECTION: Due Type Choices ---
# Purpose: Categorize what kind of fee the due is for.

class DueType(models.TextChoices):
    MONTHLY  = 'MONTHLY',  'Monthly Dues'
    AMENITY  = 'BOOKING',  'Booking Fee'
    PARKING  = 'PARKING',  'Parking Fee'
    SPECIAL  = 'SPECIAL',  'Special Assessment'
    BORROW  = 'BORROW',   'Borrowed Asset Fee'
    OTHER    = 'OTHER',    'Other'


# --- SECTION: Due Model ---
# Purpose: Represents a fee that a specific member is required to pay.
# Created by the admin. Members cannot create their own dues.

class Due(models.Model):
    """
    A billing record — what a member owes the HOA.
    Admin creates this; the member sees it on their payment page.
    """

    # Which member this due is billed to
    # NOTE: Using settings.AUTH_USER_MODEL so we reference our CustomUser correctly
    member = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='dues'
    )
    property = models.ForeignKey(
        'accounts.Property',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='dues',
        help_text="Property this due belongs to"
    )

    # What type of fee this is
    due_type = models.CharField(
        max_length=20,
        choices=DueType.choices,
        default=DueType.MONTHLY
    )

    # How much is owed
    amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        help_text="Amount owed in Philippine Peso (PHP)"
    )

    # When it must be paid by
    due_date = models.DateField(
        help_text="Deadline for payment"
    )

    # Description or notes about this due
    description = models.TextField(
        blank=True,
        help_text="e.g. Monthly dues for April 2026"
    )

    # Additional admin-created HOA fees (separate from monthly dues,
    # facility bookings, and asset borrowing).
    fee_name = models.CharField(
        max_length=32,
        blank=True,
        default='',
        choices=[
            ('SPECIAL_ASSESSMENT', 'Special Assessment'),
            ('CONSTRUCTION_RENOVATION', 'Construction / Renovation Fee'),
            ('CONSTRUCTION_BOND', 'Construction Bond / Deposit'),
            ('PARKING', 'Parking Fee'),
            ('LATE_PAYMENT', 'Late Payment Charge'),
            ('OTHER', 'Other Authorized Fee'),
        ],
        help_text="Category for an additional HOA fee"
    )
    is_additional_fee = models.BooleanField(
        default=False,
        db_index=True,
        help_text="True only for fees created through the Additional HOA Fees module"
    )
    is_refundable = models.BooleanField(
        default=False,
        help_text="Whether this additional fee/deposit is eligible for refund"
    )
    authorization_basis = models.CharField(
        max_length=20,
        choices=[
            ('BYLAWS', 'Existing bylaws / governing rules'),
            ('RESOLUTION', 'Approved HOA resolution'),
            ('PENDING', 'Pending verification or approval'),
            ('OTHER', 'Other documented basis'),
        ],
        default='PENDING',
        help_text="Documented basis for charging this fee"
    )

    # Whether this due has been fully paid and verified
    is_paid = models.BooleanField(
        default=False,
        help_text="Automatically set to True when a payment is verified"
    )
    
    # Whether this due has been archived from the member's active My Payments list
    is_archived = models.BooleanField(
        default=False,
        help_text="Archived from the member's active My Payments list"
    )

    
    # When the admin created this due record
    date_created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-due_date']

    def __str__(self):
        return f"{self.member.username} — {self.get_due_type_display()} — PHP {self.amount}"

    def is_overdue(self):
        """Returns True if this due is unpaid and past its due date."""
        return not self.is_paid and self.due_date < timezone.localdate()

# --- SECTION: Payment Status Choices ---
# Purpose: Preserve payment status values used by existing payment history records.

class PaymentStatus(models.TextChoices):
    PENDING  = 'PENDING',  'Pending Verification'  # Submitted, awaiting admin review
    VERIFIED = 'VERIFIED', 'Verified'              # Admin confirmed the payment
    REJECTED = 'REJECTED', 'Rejected'              # Admin rejected — needs resubmission


# --- SECTION: Payment Model ---
# Purpose: Preserve payment history records used by PayMongo payment history and refunds.

class Payment(models.Model):
    """
    A payment history record used by the current payment history and refund workflow.
    Keep this model and its fields until all existing views and records are migrated safely.
    """

    # Which due this payment is for
    due = models.ForeignKey(
        Due,
        on_delete=models.CASCADE,
        related_name='payments'
    )

    # Who submitted this payment (should always match due.member)
    # IMPORTANT: We store this separately for quick queries
    member = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='payments'
    )

    # Amount recorded for this payment history entry
    amount_paid = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        help_text="Amount the member claims to have paid"
    )
    
    payment_method = models.CharField(
        max_length=20,
        choices=[
            ('PAYMONGO', 'PayMongo'),
            ('CASH', 'Cash'),
        ],
        default='PAYMONGO',
    )

    # Legacy proof field retained to avoid dropping existing database data in this step.
    proof_image = models.ImageField(
    upload_to='payments/proofs/',
    blank=True,
    null=True,
    help_text="Upload a screenshot or photo of your payment receipt"
    )

    reference_number = models.CharField(
        max_length=100,
        help_text="Payment reference number"
    )

    # Current verification status
    status = models.CharField(
        max_length=20,
        choices=PaymentStatus.choices,
        default=PaymentStatus.PENDING
    )

    # Whether this submission is hidden from the admin's active submissions list.
    is_archived = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Archived from the admin payment submissions list"
    )

    # Admin's note when verifying or rejecting
    admin_remarks = models.TextField(
        blank=True,
        help_text="Admin note explaining verification or rejection"
    )

    # When the member submitted this payment
    date_submitted = models.DateTimeField(auto_now_add=True)

    # When the admin verified or rejected it (set manually in the view)
    date_reviewed = models.DateTimeField(
        null=True,
        blank=True
    )

    class Meta:
        ordering = ['-date_submitted']

    def __str__(self):
        return f"{self.member.username} — PHP {self.amount_paid} — {self.status}"

# --- SECTION: PayMongo Transaction ---
# Purpose: Tracks payments made through PayMongo Checkout.

class PayMongoTransactionStatus(models.TextChoices):
    PENDING = 'PENDING', 'Pending'
    PAID = 'PAID', 'Paid'
    FAILED = 'FAILED', 'Failed'
    CANCELLED = 'CANCELLED', 'Cancelled'


class PayMongoTransaction(models.Model):
    """
    Records a PayMongo Checkout transaction for a specific Due.
    """

    # The HOA due being paid
    due = models.ForeignKey(
        Due,
        on_delete=models.CASCADE,
        related_name='paymongo_transactions'
    )
    # Monthly dues covered by this transaction.
    # Used for advance payments covering multiple months.
    covered_dues = models.ManyToManyField(
        Due,
        blank=True,
        related_name='covered_paymongo_transactions',
        help_text='Monthly dues covered by this PayMongo transaction'
    )

    # Member who initiated the payment
    member = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='paymongo_transactions'
    )

    # PayMongo Checkout Session ID
    checkout_session_id = models.CharField(
        max_length=150,
        unique=True
    )

    # PayMongo Payment ID
    payment_id = models.CharField(
        max_length=150,
        blank=True,
        null=True
    )

    # Amount sent to PayMongo
    amount = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )

    # Current payment status
    status = models.CharField(
        max_length=20,
        choices=PayMongoTransactionStatus.choices,
        default=PayMongoTransactionStatus.PENDING
    )

    # PayMongo transaction/reference ID if available
    reference_number = models.CharField(
        max_length=150,
        blank=True,
        null=True
    )

    # Checkout URL returned by PayMongo
    checkout_url = models.URLField(
        max_length=500,
        blank=True,
        null=True
    )

    # PayMongo webhook event ID
    # Used to help prevent processing the same webhook twice.
    event_id = models.CharField(
        max_length=150,
        blank=True,
        null=True,
        unique=True
    )

    # When this transaction was created
    date_created = models.DateTimeField(
        auto_now_add=True
    )

    # When PayMongo confirmed the payment
    date_paid = models.DateTimeField(
        blank=True,
        null=True
    )

    class Meta:
        ordering = ['-date_created']

    def __str__(self):
        return (
            f"{self.member.username} — "
            f"PHP {self.amount} — "
            f"{self.status}"
        )

# --- SECTION: Payment Settings (Singleton) ---
# Purpose: Stores the monthly dues settings configured by the HOA administrator.
# PayMongo checkout handles online payments; legacy GCash/bank settings are removed.

class PaymentSettings(models.Model):
    # Fixed monthly amount selected by the HOA administrator.
    monthly_due_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0.00,
        validators=[MinValueValidator(0)],
        help_text="Fixed monthly dues amount per property, regardless of lot size"
    )
    # Fixed monthly amount per approved tenant.
    monthly_tenant_due_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0.00,
        validators=[MinValueValidator(0)],
        help_text="Fixed monthly dues amount per tenant"
    )
    # Legacy field retained so existing database data is not dropped.
    monthly_due_rate_per_sqm = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=0.00,
        help_text="Monthly dues rate per square meter of lot size"
    )
    monthly_due_day = models.PositiveSmallIntegerField(
        default=5,
        validators=[
            MinValueValidator(1),
            MaxValueValidator(28),
        ],
        help_text="Day of the month when monthly dues are due"
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Payment Settings"
        verbose_name_plural = "Payment Settings"

    def __str__(self):
        return "Payment Settings"

    def save(self, *args, **kwargs):
        # Enforce singleton: always use pk=1
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class AdditionalFeeRefund(models.Model):
    """Refund audit trail for admin-created refundable HOA fees."""

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Pending confirmation'
        REFUNDED = 'REFUNDED', 'Refunded'
        FAILED = 'FAILED', 'Failed'

    class Method(models.TextChoices):
        CASH = 'CASH', 'Cash'
        PAYMONGO = 'PAYMONGO', 'PayMongo'

    due = models.ForeignKey(Due, on_delete=models.PROTECT, related_name='additional_fee_refunds')
    payment = models.ForeignKey(Payment, on_delete=models.PROTECT, null=True, blank=True, related_name='additional_fee_refunds')
    amount = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0.01)])
    method = models.CharField(max_length=20, choices=Method.choices)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    reference = models.CharField(max_length=150, blank=True)
    remarks = models.TextField(blank=True)
    paymongo_refund_id = models.CharField(max_length=150, blank=True, null=True, unique=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='created_additional_fee_refunds')
    created_at = models.DateTimeField(auto_now_add=True)
    refunded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"Refund for Due #{self.due_id} — PHP {self.amount} — {self.status}"
