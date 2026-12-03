"""
FILE: community/models.py
WHAT IT IS: Database models for the community app
WHAT IT DOES: Defines Announcement, Complaint (complaints and service requests), Donation, and Notification
"""

from django.db import models
from django.conf import settings


# --- SECTION: Announcement Model ---

class AnnouncementStatus(models.TextChoices):
    DRAFT     = 'DRAFT',     'Draft'
    PUBLISHED = 'PUBLISHED', 'Published'


class Announcement(models.Model):
    posted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='announcements'
    )
    title = models.CharField(max_length=200, help_text="Short title of the announcement")
    content = models.TextField(help_text="Full body of the announcement")
    status = models.CharField(
        max_length=20,
        choices=AnnouncementStatus.choices,
        default=AnnouncementStatus.DRAFT
    )
    event_date = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Optional: date and time of the event (leave blank for general announcements)"
    )
    date_created = models.DateTimeField(auto_now_add=True)
    date_updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-date_created']

    def __str__(self):
        return f"[{self.status}] {self.title}"


# --- SECTION: Complaint / Service Request Model ---

class ComplaintKind(models.TextChoices):
    COMPLAINT = 'COMPLAINT', 'Complaint'
    REQUEST   = 'REQUEST',   'Service Request'


class ComplaintCategory(models.TextChoices):
    MAINTENANCE  = 'MAINTENANCE',  'Maintenance / Repair'
    NOISE        = 'NOISE',        'Noise Complaint'
    SECURITY     = 'SECURITY',     'Security Concern'
    CLEANLINESS  = 'CLEANLINESS',  'Cleanliness / Sanitation'
    BILLING      = 'BILLING',      'Billing Concern'
    OTHER        = 'OTHER',        'Other'


class ComplaintStatus(models.TextChoices):
    RECEIVED    = 'RECEIVED',    'Received'
    IN_PROGRESS = 'IN_PROGRESS', 'In Progress'
    RESOLVED    = 'RESOLVED',    'Resolved'


class Complaint(models.Model):
    """
    A complaint or a service request submitted by a member.
    kind decides which one it is. Only COMPLAINT entries have a category.
    """

    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='complaints'
    )

    kind = models.CharField(
        max_length=20,
        choices=ComplaintKind.choices,
        default=ComplaintKind.COMPLAINT,
        db_index=True,
    )

    # Blank for service requests
    category = models.CharField(
        max_length=20,
        choices=ComplaintCategory.choices,
        blank=True,
        default='',
    )

    subject = models.CharField(
        max_length=200,
        help_text="Brief subject of your complaint or request"
    )

    description = models.TextField(
        help_text="Describe your complaint or request in detail"
    )

    status = models.CharField(
        max_length=20,
        choices=ComplaintStatus.choices,
        default=ComplaintStatus.RECEIVED
    )

    admin_notes = models.TextField(
        blank=True,
        help_text="Admin notes on how this is being handled"
    )

    date_submitted = models.DateTimeField(auto_now_add=True)
    date_updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-date_submitted']

    def __str__(self):
        return f"{self.submitted_by.username} — {self.subject} [{self.status}]"


# --- SECTION: Donation Model ---

class DonationType(models.TextChoices):
    MONETARY = 'MONETARY', 'Monetary (Cash / Bank Transfer)'
    PHYSICAL = 'PHYSICAL', 'Physical Item / Goods'


class Donation(models.Model):
    donor_name = models.CharField(max_length=200, help_text="Full name of the donor")
    donation_type = models.CharField(
        max_length=20,
        choices=DonationType.choices,
        default=DonationType.MONETARY
    )
    amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Amount donated in PHP (for monetary donations)"
    )
    item_description = models.TextField(
        blank=True,
        help_text="Description of the physical item donated"
    )
    fund_allocation = models.TextField(
        blank=True,
        help_text="Notes on how this donation was or will be used"
    )
    date_received = models.DateField(help_text="Date the donation was received")
    logged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='logged_donations'
    )
    date_created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date_received']

    def __str__(self):
        if self.donation_type == DonationType.MONETARY:
            return f"{self.donor_name} — PHP {self.amount} on {self.date_received}"
        return f"{self.donor_name} — {self.item_description[:40]} on {self.date_received}"


# --- SECTION: Notification Model ---

class Notification(models.Model):
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='notifications'
    )
    title = models.CharField(max_length=160)
    message = models.TextField()
    url = models.CharField(max_length=255, blank=True)
    is_read = models.BooleanField(default=False)
    date_created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date_created']

    def __str__(self):
        return f"{self.recipient.username} - {self.title}"