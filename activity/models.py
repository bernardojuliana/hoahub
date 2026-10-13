from django.db import models
from django.conf import settings


class Activity(models.Model):

    ACTIVITY_TYPES = [
        ('BOOKING', 'Bookings'),
        ('PAYMENT', 'Payments'),
        ('REFUND', 'Refunds'),
        ('ASSET', 'Assets'),
        ('COMPLAINT', 'Complaints'),
        ('DUES', 'Dues'),
        ('EVENT', 'Events'),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='activities'
    )

    activity_type = models.CharField(
        max_length=20,
        choices=ACTIVITY_TYPES
    )

    title = models.CharField(
        max_length=255
    )

    description = models.TextField(
        blank=True
    )

    status = models.CharField(
        max_length=50,
        blank=True
    )

    is_archived = models.BooleanField(
        default=False,
        db_index=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return (
            f"{self.user.username} - "
            f"{self.activity_type} - "
            f"{self.title}"
        )