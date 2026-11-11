from django.db import models
from django.conf import settings


class AssetStatus(models.TextChoices):
    AVAILABLE   = 'AVAILABLE',   'Available'
    BORROWED    = 'BORROWED',    'Borrowed'
    MAINTENANCE = 'MAINTENANCE', 'Under Maintenance'
    DAMAGED     = 'DAMAGED',     'Damaged'


class AssetCategory(models.TextChoices):
    FURNITURE   = 'FURNITURE',   'Furniture'
    EQUIPMENT   = 'EQUIPMENT',   'Equipment'
    CANOPY      = 'CANOPY',      'Canopy / Tent'
    SPORTS      = 'SPORTS',      'Sports Equipment'
    CLEANING    = 'CLEANING',    'Cleaning Supplies'
    OTHER       = 'OTHER',       'Other'


class Asset(models.Model):
    name = models.CharField(
        max_length=100,
        help_text="Name of the asset (e.g., Monobloc Chair, Folding Table)"
    )
    category = models.CharField(
        max_length=20,
        choices=AssetCategory.choices,
        default=AssetCategory.OTHER
    )
    quantity = models.PositiveIntegerField(
        default=1,
        help_text="Total number of units owned by the HOA"
    )
    quantity_available = models.PositiveIntegerField(
        default=1,
        help_text="Number of units currently available for borrowing"
    )
    condition = models.CharField(
        max_length=100,
        blank=True,
        help_text="Describe the condition (e.g., Good, Fair, Needs repair)"
    )
    status = models.CharField(
        max_length=20,
        choices=AssetStatus.choices,
        default=AssetStatus.AVAILABLE
    )
    description = models.TextField(
        blank=True,
        help_text="Additional notes about this asset"
    )
    purchase_date = models.DateField(
        null=True,
        blank=True,
        help_text="Date the asset was purchased"
    )
    expected_lifespan_months = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Expected useful lifespan in months"
    )
    maintenance_history = models.TextField(
        blank=True,
        help_text="Maintenance, repair, and inspection notes"
    )
    disposal_status = models.CharField(
        max_length=20,
        choices=[
            ('ACTIVE', 'Active'),
            ('FOR_DISPOSAL', 'For Disposal'),
            ('DISPOSED', 'Disposed'),
        ],
        default='ACTIVE',
        help_text="Disposal lifecycle state"
    )
    photo = models.ImageField(
        upload_to='assets/photos/',
        blank=True,
        null=True,
        help_text="Optional photo of the asset"
    )
    # Per-unit rental fee charged to tenants (non-homeowners)
    rental_fee = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=0.00,
        help_text="Daily rental fee per unit charged to non-homeowner tenants (₱)"
    )
    # Per-unit security deposit charged to homeowners (refundable)
    security_deposit = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=0.00,
        help_text="Refundable security deposit per unit per day charged to homeowners (₱)"
    )
    date_added = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['category', 'name']

    def __str__(self):
        return f"{self.name} ({self.get_status_display()})"

    def is_available(self):
        return self.status == AssetStatus.AVAILABLE and self.quantity_available > 0


class BorrowStatus(models.TextChoices):
    PENDING  = 'PENDING',  'Pending'
    APPROVED = 'APPROVED', 'Approved'
    PICKED_UP = 'PICKED_UP', 'Picked Up'
    REJECTED = 'REJECTED', 'Rejected'
    CANCELLED = 'CANCELLED', 'Cancelled'
    RETURNED = 'RETURNED', 'Returned'


class FeeType(models.TextChoices):
    RENTAL_FEE       = 'RENTAL_FEE',       'Rental Fee'
    SECURITY_DEPOSIT = 'SECURITY_DEPOSIT', 'Security Deposit'


class FeeStatus(models.TextChoices):
    NOT_APPLICABLE = 'NOT_APPLICABLE', 'Not Applicable'
    PENDING = 'PENDING', 'Pending Payment'
    PAID = 'PAID', 'Paid'
    PENDING_REFUND = 'PENDING_REFUND', 'Pending Refund'
    RETURNED = 'RETURNED', 'Deposit Returned'
    DEDUCTED = 'DEDUCTED', 'Deposit Deducted'
    FORFEITED = 'FORFEITED', 'Deposit Forfeited'
    REFUNDED = 'REFUNDED', 'Deposit Refunded'

class BorrowRequest(models.Model):
    is_archived = models.BooleanField(default=False, db_index=True)
    member = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='borrow_requests'
    )
    asset = models.ForeignKey(
        Asset,
        on_delete=models.CASCADE,
        related_name='borrow_requests'
    )
    quantity_requested = models.PositiveIntegerField(
        default=1,
        help_text="Number of units being requested"
    )
    purpose = models.TextField(
        help_text="Reason for borrowing this asset"
    )
    borrow_date = models.DateField(
        help_text="Date they plan to use the asset"
    )
    return_date = models.DateField(
        null=True,
        blank=True,
        help_text="Expected return date selected by the borrower"
    )
    actual_return_date = models.DateField(
        null=True,
        blank=True,
        help_text="Actual date the asset was returned"
    )
    inventory_deducted = models.BooleanField(
        default=False,
        help_text="Whether this request has already deducted units from available inventory"
    )
    picked_up_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=20,
        choices=BorrowStatus.choices,
        default=BorrowStatus.PENDING
    )
    admin_remarks = models.TextField(
        blank=True,
        help_text="Admin notes when approving or rejecting"
    )
    # Fee tracking fields
    fee_type = models.CharField(
        max_length=20,
        choices=FeeType.choices,
        blank=True,
        help_text="Type of fee: rental fee (tenant) or security deposit (homeowner)"
    )
    fee_amount = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=0.00,
        help_text="Total fee/deposit amount for this request"
    )
    fee_status = models.CharField(
        max_length=20,
        choices=FeeStatus.choices,
        default=FeeStatus.NOT_APPLICABLE,
        help_text="Payment status of the fee/deposit"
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
        upload_to='assets/deposit_returns/',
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
    date_requested = models.DateTimeField(auto_now_add=True)

    @property
    def has_returned_deposit(self):
        return self.fee_status in [FeeStatus.RETURNED, FeeStatus.REFUNDED] and self.deposit_returned_at is not None

    class Meta:
        ordering = ['-date_requested']

    def __str__(self):
        return f"{self.member.username} → {self.asset.name} ({self.status})"


class DamageReport(models.Model):
    borrow_request = models.OneToOneField(
        BorrowRequest,
        on_delete=models.CASCADE,
        related_name='damage_report'
    )
    description = models.TextField(
        help_text="Describe the damage to the asset"
    )
    photo = models.ImageField(
        upload_to='assets/damage_reports/',
        blank=True,
        null=True,
        help_text="Photo of the damage (optional)"
    )
    date_filed = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Damage Report: {self.borrow_request.asset.name} by {self.borrow_request.member.username}"
