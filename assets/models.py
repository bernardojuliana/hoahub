"""
FILE: assets/models.py
WHAT IT IS: Database models for the assets app
WHAT IT DOES: Defines Asset and BorrowRequest models for HOA inventory management
WHY IT EXISTS: The HOA needs to track physical assets (chairs, tents, equipment)
               and manage borrowing requests from members.
"""

from django.db import models
from django.conf import settings


# --- SECTION: Asset Status Choices ---
# Purpose: Define the possible states an asset can be in.

class AssetStatus(models.TextChoices):
    AVAILABLE   = 'AVAILABLE',   'Available'       # Ready to be borrowed
    BORROWED    = 'BORROWED',    'Borrowed'         # Currently on loan
    MAINTENANCE = 'MAINTENANCE', 'Under Maintenance' # Being repaired
    DAMAGED     = 'DAMAGED',     'Damaged'          # Broken, not usable


# --- SECTION: Asset Category Choices ---
# Purpose: Group assets by type for easier filtering.

class AssetCategory(models.TextChoices):
    FURNITURE   = 'FURNITURE',   'Furniture'        # Chairs, tables
    EQUIPMENT   = 'EQUIPMENT',   'Equipment'        # Generators, sound systems
    CANOPY      = 'CANOPY',      'Canopy / Tent'    # Event tents
    SPORTS      = 'SPORTS',      'Sports Equipment' # Balls, nets
    CLEANING    = 'CLEANING',    'Cleaning Supplies'
    OTHER       = 'OTHER',       'Other'


# --- SECTION: Asset Model ---
# Purpose: Represents a physical item owned by the HOA that can be borrowed.

class Asset(models.Model):
    """
    A physical asset owned by the HOA.
    Examples: folding chairs, long tables, sound system, generator, tent.
    """

    # What the asset is called
    name = models.CharField(
        max_length=100,
        help_text="Name of the asset (e.g., Monobloc Chair, Folding Table)"
    )

    # What type of asset it is
    category = models.CharField(
        max_length=20,
        choices=AssetCategory.choices,
        default=AssetCategory.OTHER
    )

    # How many units of this asset the HOA owns
    quantity = models.PositiveIntegerField(
        default=1,
        help_text="Total number of units owned by the HOA"
    )

    # How many are currently available to borrow
    quantity_available = models.PositiveIntegerField(
        default=1,
        help_text="Number of units currently available for borrowing"
    )

    # Physical condition description
    condition = models.CharField(
        max_length=100,
        blank=True,
        help_text="Describe the condition (e.g., Good, Fair, Needs repair)"
    )

    # Current availability status
    status = models.CharField(
        max_length=20,
        choices=AssetStatus.choices,
        default=AssetStatus.AVAILABLE
    )

    # Optional description or notes about the asset
    description = models.TextField(
        blank=True,
        help_text="Additional notes about this asset"
    )

    # Photo of the asset (optional)
    photo = models.ImageField(
        upload_to='assets/photos/',
        blank=True,
        null=True,
        help_text="Optional photo of the asset"
    )

    # When this asset was added to the inventory
    date_added = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['category', 'name']

    def __str__(self):
        return f"{self.name} ({self.get_status_display()})"

    def is_available(self):
        """Returns True if this asset has units available to borrow."""
        return self.status == AssetStatus.AVAILABLE and self.quantity_available > 0


# --- SECTION: Borrow Request Status Choices ---
# Purpose: Track the lifecycle of a borrow request.

class BorrowStatus(models.TextChoices):
    PENDING  = 'PENDING',  'Pending'   # Submitted, waiting for admin review
    APPROVED = 'APPROVED', 'Approved'  # Admin approved the request
    REJECTED = 'REJECTED', 'Rejected'  # Admin rejected the request
    RETURNED = 'RETURNED', 'Returned'  # Asset has been returned


# --- SECTION: Borrow Request Model ---
# Purpose: A member's request to borrow an asset from the HOA.

class BorrowRequest(models.Model):
    """
    Tracks a member's request to borrow an HOA asset.

    Lifecycle:
      Member submits request → PENDING
      Admin approves → APPROVED (asset quantity_available decreases)
      Member returns asset → RETURNED (asset quantity_available increases)
      Admin rejects → REJECTED
    """

    # Which member is requesting to borrow
    # NOTE: We link to the custom user model using settings.AUTH_USER_MODEL
    #       so we don't hardcode the User model path
    member = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='borrow_requests'
    )

    # Which asset they want to borrow
    asset = models.ForeignKey(
        Asset,
        on_delete=models.CASCADE,
        related_name='borrow_requests'
    )

    # How many units they want to borrow
    quantity_requested = models.PositiveIntegerField(
        default=1,
        help_text="Number of units being requested"
    )

    # Why they need it
    purpose = models.TextField(
        help_text="Reason for borrowing this asset"
    )

    # When they plan to use it
    borrow_date = models.DateField(
        help_text="Date they plan to use the asset"
    )

    # When they will return it
    return_date = models.DateField(
        help_text="Date they plan to return the asset"
    )

    # Current status of the request
    status = models.CharField(
        max_length=20,
        choices=BorrowStatus.choices,
        default=BorrowStatus.PENDING
    )

    # Admin remarks when approving or rejecting
    admin_remarks = models.TextField(
        blank=True,
        help_text="Admin notes when approving or rejecting"
    )

    # When the request was submitted
    date_requested = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date_requested']

    def __str__(self):
        return f"{self.member.username} → {self.asset.name} ({self.status})"


# --- SECTION: Damage Report Model ---
# Purpose: A member reports that a borrowed asset was damaged.

class DamageReport(models.Model):
    """
    Filed when a borrowed asset is returned in damaged condition.
    Links to the original BorrowRequest for context.
    """

    # Which borrow request this damage report is for
    borrow_request = models.OneToOneField(
        BorrowRequest,
        on_delete=models.CASCADE,
        related_name='damage_report'
    )

    # Description of the damage
    description = models.TextField(
        help_text="Describe the damage to the asset"
    )

    # Photo evidence of the damage
    # IMPORTANT: Only jpg, png allowed — validated in forms.py
    photo = models.ImageField(
        upload_to='assets/damage_reports/',
        blank=True,
        null=True,
        help_text="Photo of the damage (optional)"
    )

    # When the report was filed
    date_filed = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Damage Report: {self.borrow_request.asset.name} by {self.borrow_request.member.username}"
