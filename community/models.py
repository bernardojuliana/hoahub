"""
FILE: community/models.py
WHAT IT IS: Database models for the community app
WHAT IT DOES: Defines Announcement, Complaint, and Donation models
WHY IT EXISTS: The HOA needs tools for communication (announcements),
               issue tracking (complaints/requests), and transparency (donations).

Three models:
  Announcement → Admin posts news/updates visible to all members
  Complaint    → Member submits a complaint or service request; admin tracks it
  Donation     → Admin logs monetary or physical donations received by the HOA
"""

from django.db import models
from django.conf import settings


# --- SECTION: Announcement Model ---
# Purpose: HOA news, reminders, and updates posted by the admin.

class AnnouncementStatus(models.TextChoices):
    DRAFT     = 'DRAFT',     'Draft'      # Not yet visible to members
    PUBLISHED = 'PUBLISHED', 'Published'  # Visible to all members


class Announcement(models.Model):
    """
    An official HOA announcement posted by the admin.
    Only PUBLISHED announcements are visible to regular members.
    DRAFT announcements are only visible in the admin management view.
    """

    # Who posted this announcement (always an admin)
    posted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='announcements'
    )

    title = models.CharField(
        max_length=200,
        help_text="Short title of the announcement"
    )

    content = models.TextField(
        help_text="Full body of the announcement"
    )

    # Draft = only admin sees it; Published = all members see it
    status = models.CharField(
        max_length=20,
        choices=AnnouncementStatus.choices,
        default=AnnouncementStatus.DRAFT
    )

    # Optional event date — set this for meetings, assemblies, or scheduled events
    event_date = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Optional: date and time of the event (leave blank for general announcements)"
    )

    # When this was first created
    date_created = models.DateTimeField(auto_now_add=True)

    # When it was last edited
    date_updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-date_created']

    def __str__(self):
        return f"[{self.status}] {self.title}"


# --- SECTION: Complaint / Request Model ---
# Purpose: Members submit complaints or service requests; admin tracks and resolves them.

class ComplaintCategory(models.TextChoices):
    MAINTENANCE  = 'MAINTENANCE',  'Maintenance / Repair'
    NOISE        = 'NOISE',        'Noise Complaint'
    SECURITY     = 'SECURITY',     'Security Concern'
    CLEANLINESS  = 'CLEANLINESS',  'Cleanliness / Sanitation'
    BILLING      = 'BILLING',      'Billing Concern'
    OTHER        = 'OTHER',        'Other'


class ComplaintStatus(models.TextChoices):
    RECEIVED    = 'RECEIVED',    'Received'      # Just submitted
    IN_PROGRESS = 'IN_PROGRESS', 'In Progress'   # Admin is working on it
    RESOLVED    = 'RESOLVED',    'Resolved'      # Issue has been resolved


class Complaint(models.Model):
    """
    A complaint or service request submitted by a member.
    Admin can update the status as they work on it.
    Members can track the status of their own submissions.
    """

    # Who submitted this complaint
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='complaints'
    )

    # What type of complaint this is
    category = models.CharField(
        max_length=20,
        choices=ComplaintCategory.choices,
        default=ComplaintCategory.OTHER
    )

    # Short subject line
    subject = models.CharField(
        max_length=200,
        help_text="Brief subject of your complaint or request"
    )

    # Full description of the issue
    description = models.TextField(
        help_text="Describe your complaint or request in detail"
    )

    # Current resolution status
    status = models.CharField(
        max_length=20,
        choices=ComplaintStatus.choices,
        default=ComplaintStatus.RECEIVED
    )

    # Admin's notes or update on the complaint
    admin_notes = models.TextField(
        blank=True,
        help_text="Admin notes on how this complaint is being handled"
    )

    # When it was submitted
    date_submitted = models.DateTimeField(auto_now_add=True)

    # When the status was last updated
    date_updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-date_submitted']

    def __str__(self):
        return f"{self.submitted_by.username} — {self.subject} [{self.status}]"


# --- SECTION: Donation Model ---
# Purpose: Admin logs donations received by the HOA for transparency.

class DonationType(models.TextChoices):
    MONETARY = 'MONETARY', 'Monetary (Cash / Bank Transfer)'
    PHYSICAL = 'PHYSICAL', 'Physical Item / Goods'


class Donation(models.Model):
    """
    A donation record logged by the admin.
    Can be monetary (cash, bank transfer) or physical (goods, equipment).
    Visible to all members as a transparency measure.
    """

    # Name of the donor (may not be a registered user)
    donor_name = models.CharField(
        max_length=200,
        help_text="Full name of the donor"
    )

    # Type of donation
    donation_type = models.CharField(
        max_length=20,
        choices=DonationType.choices,
        default=DonationType.MONETARY
    )

    # For monetary donations — how much was given
    amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Amount donated in PHP (for monetary donations)"
    )

    # For physical donations — what was given
    item_description = models.TextField(
        blank=True,
        help_text="Description of the physical item donated"
    )

    # What the donation was used for / allocated to
    fund_allocation = models.TextField(
        blank=True,
        help_text="Notes on how this donation was or will be used"
    )

    # When the donation was received
    date_received = models.DateField(
        help_text="Date the donation was received"
    )

    # Who logged this entry
    logged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='logged_donations'
    )

    # When this record was created in the system
    date_created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date_received']

    def __str__(self):
        if self.donation_type == DonationType.MONETARY:
            return f"{self.donor_name} — PHP {self.amount} on {self.date_received}"
        return f"{self.donor_name} — {self.item_description[:40]} on {self.date_received}"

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
