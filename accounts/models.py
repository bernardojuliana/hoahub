"""
FILE: accounts/models.py
WHAT IT IS: Database models for the accounts app
WHAT IT DOES: Defines the CustomUser model with HOA-specific fields like role and address
WHY IT EXISTS: Django's default User model doesn't have fields for HOA roles
              (Admin, Homeowner, Tenant), so we extend it with our own fields.
"""

import uuid

from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils import timezone
from django.conf import settings


# --- SECTION: Role Choices ---
# Purpose: Define the three user roles in the HOA system.
# Each user can be an Admin, a Homeowner, or a Tenant.

class UserRole(models.TextChoices):
    ADMIN     = 'ADMIN',     'Admin'       # HOA staff/manager
    HOMEOWNER = 'HOMEOWNER', 'Homeowner'   # Property owner
    TENANT    = 'TENANT',    'Tenant'      # Renter/occupant


# --- SECTION: Custom User Model ---
# Purpose: Extend Django's built-in User model with HOA-specific fields.
# NOTE: We inherit from AbstractUser so we keep all of Django's auth features
#       (password hashing, sessions, permissions) while adding our own fields.

class CustomUser(AbstractUser):
    """
    The main user model for HOA Hub.
    Extends Django's AbstractUser with:
      - role: What type of user this is (Admin, Homeowner, Tenant)
      - address: Which unit/house they live in
      - contact_number: Phone number for HOA contact
      - is_approved: Admin must approve new accounts before they can log in
    """

    # What type of HOA member this user is
    role = models.CharField(
        max_length=20,
        choices=UserRole.choices,
        default=UserRole.HOMEOWNER,
        help_text="User's role in the HOA system"
    )
    
    # Admin-assigned homeowner classification
    class HomeownerClassification(models.TextChoices):
        NEW = 'NEW', 'New Homeowner'
        EXISTING_NEW_USER = (
            'EXISTING_NEW_USER',
            'Existing Homeowner — New User'
        )

    homeowner_classification = models.CharField(
        max_length=30,
        choices=HomeownerClassification.choices,
        blank=True,
        default='',
        help_text='Classification assigned by the HOA admin'
    )

    monthly_dues_effective_date = models.DateField(
        null=True,
        blank=True,
        help_text='Date from which monthly dues may be generated'
    )

    # Tenant classification and effective date are independent of homeowner dues settings.
    class TenantClassification(models.TextChoices):
        NEW = 'NEW', 'New Tenant'
        EXISTING_NEW_USER = (
            'EXISTING_NEW_USER',
            'Existing Tenant — New User'
        )

    tenant_classification = models.CharField(
        max_length=30,
        choices=TenantClassification.choices,
        blank=True,
        default='',
        help_text='Classification assigned by the HOA admin'
    )

    tenant_effective_date = models.DateField(
        null=True,
        blank=True,
        help_text='Effective date assigned to the tenant by the HOA admin'
    )

    # Their house/unit address in the HOA
    address = models.CharField(
        max_length=255,
        blank=True,
        help_text="House or unit address within the subdivision"
    )

    block = models.CharField(
        max_length=50,
        blank=True,
        help_text="Subdivision block number/name"
    )

    lot = models.CharField(
        max_length=50,
        blank=True,
        help_text="Subdivision lot number/name"
    )

    street = models.CharField(
        max_length=100,
        blank=True,
        help_text="Subdivision street name"
    )

    lot_size_sqm = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0.00,
        help_text="Lot size in square meters, used for monthly dues"
    )

    linked_homeowner = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        limit_choices_to={'role': UserRole.HOMEOWNER},
        related_name='tenant_accounts',
        help_text="Existing homeowner account linked to this tenant"
    )

    landlord_name = models.CharField(
        max_length=150,
        blank=True,
        help_text="Manual landlord/homeowner name for tenant records"
    )

    landlord_contact_number = models.CharField(
        max_length=20,
        blank=True,
        help_text="Manual landlord/homeowner contact number"
    )

    landlord_address = models.CharField(
        max_length=255,
        blank=True,
        help_text="Manual landlord/homeowner address for tenant records"
    )

    is_in_good_standing = models.BooleanField(
        default=True,
        help_text="Approved member with no unpaid dues, late payments, or active violations"
    )

    terms_accepted = models.BooleanField(
        default=False,
        help_text="User accepted the HOA terms and conditions during registration"
    )

    # Contact number for HOA communications
    contact_number = models.CharField(
        max_length=20,
        blank=True,
        help_text="Phone number for HOA contact"
    )

    # Must verify email before account is visible to admin for approval
    email_verified = models.BooleanField(
        default=False,
        help_text="User has verified their email address"
    )

    # IMPORTANT: New accounts must be approved by admin before logging in
    # This prevents unauthorized people from accessing the HOA system
    is_approved = models.BooleanField(
        default=False,
        help_text="Admin must approve this account before the user can log in"
    )
        # Account deletion — keeps all historical records
    is_deleted = models.BooleanField(
        default=False,
        help_text="Marks the account as deleted without removing historical records"
    )

    deleted_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Date and time when the account was deleted"
    )

    # Profile picture — displayed in the navbar and profile page
    # IMPORTANT: Only jpg, png allowed — validated in forms.py
    profile_picture = models.ImageField(
        upload_to='profile_pictures/',  # Saved inside media/profile_pictures/
        blank=True,
        null=True,
        help_text="Upload a profile picture (JPG, PNG — max 2MB)"
    )

    # Document upload — for rental agreements, valid IDs, proof of residency
    # IMPORTANT: Only jpg, png, pdf allowed — validated in forms.py
    document = models.FileField(
        upload_to='documents/',   # Saved inside media/documents/
        blank=True,
        null=True,
        help_text="Upload a valid ID, rental agreement, or proof of residency (JPG, PNG, PDF only)"
    )

    def __str__(self):
        """String representation — shows in Django admin and dropdowns"""
        return f"{self.get_full_name() or self.username} ({self.role})"

    def is_admin(self):
        """Helper method — returns True if this user is an Admin"""
        return self.role == UserRole.ADMIN

    def is_homeowner(self):
        """Helper method — returns True if this user is a Homeowner"""
        return self.role == UserRole.HOMEOWNER

    def is_tenant(self):
        """Helper method — returns True if this user is a Tenant"""
        return self.role == UserRole.TENANT

class Property(models.Model):
    homeowner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='properties',
        limit_choices_to={'role': 'HOMEOWNER'},
    )

    block = models.CharField(max_length=50)
    lot = models.CharField(max_length=50)
    street = models.CharField(max_length=100, blank=True)

    lot_size_sqm = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0.00,
    )

    address = models.CharField(max_length=255, blank=True)
    monthly_dues_effective_date = models.DateField(
        null=True,
        blank=True,
        help_text="Date from which monthly dues may be generated for this property",
    )
    is_active = models.BooleanField(default=True)
    date_created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['block', 'lot']
        verbose_name_plural = 'Properties'

    def __str__(self):
        return f'Block {self.block}, Lot {self.lot} — {self.homeowner.username}'
    
class PendingRegistration(models.Model):
    """
    Temporary registration data.

    This is used before the user verifies their email.
    No CustomUser account is created until verification is completed.
    """

    verification_token = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        editable=False
    )

    username = models.CharField(max_length=150)
    first_name = models.CharField(max_length=150)
    last_name = models.CharField(max_length=150)
    email = models.EmailField()

    role = models.CharField(
        max_length=20,
        choices=UserRole.choices
    )

    block = models.CharField(max_length=50, blank=True)
    lot = models.CharField(max_length=50, blank=True)
    street = models.CharField(max_length=100, blank=True)
    lot_size_sqm = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0.00
    )
    address = models.CharField(max_length=255, blank=True)

    # Stores all properties submitted during homeowner registration.
    property_data = models.JSONField(default=list, blank=True)

    contact_number = models.CharField(max_length=20, blank=True)

    linked_homeowner = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='pending_registrations'
    )

    landlord_name = models.CharField(max_length=150, blank=True)
    landlord_contact_number = models.CharField(max_length=20, blank=True)
    landlord_address = models.CharField(max_length=255, blank=True)

    password = models.CharField(max_length=128)

    document = models.FileField(
        upload_to='pending_documents/',
        blank=True,
        null=True
    )

    terms_accepted = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)

    expires_at = models.DateTimeField()

    def is_expired(self):
        return timezone.now() >= self.expires_at

    def __str__(self):
        return f"{self.username} - Pending Registration"

class PropertyTransferRecord(models.Model):
    """Audit history for changes in property ownership."""

    property = models.ForeignKey(
        Property,
        on_delete=models.PROTECT,
        related_name="transfer_records",
    )
    previous_homeowner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="property_transfers_out",
        limit_choices_to={"role": UserRole.HOMEOWNER},
    )
    new_homeowner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="property_transfers_in",
        limit_choices_to={"role": UserRole.HOMEOWNER},
    )
    transferred_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="property_transfers_processed",
    )
    notes = models.TextField(blank=True)
    transferred_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-transferred_at"]
        verbose_name = "Property transfer record"
        verbose_name_plural = "Property transfer records"

    def __str__(self):
        return (
            f"Block {self.property.block}, Lot {self.property.lot}: "
            f"{self.previous_homeowner} → {self.new_homeowner}"
        )
