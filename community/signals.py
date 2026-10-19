
import logging

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import Notification

logger = logging.getLogger(__name__)


def send_notification_email(notification_id):
    try:
        notification = (
            Notification.objects
            .select_related("recipient")
            .get(pk=notification_id)
        )

        recipient = notification.recipient

        if not recipient.email:
            logger.warning(
                "No email address for notification %s",
                notification_id,
            )
            return

        site_url = "https://www.delnaciavillage.com"
        target_url = notification.url or "/"

        if target_url.startswith("/"):
            target_url = site_url + target_url

        body = (
            f"Hello {recipient.get_full_name() or recipient.username},\n\n"
            f"{notification.message}\n\n"
            f"View details: {target_url}\n\n"
            "DNV4 HOA"
        )

        send_mail(
            subject=f"DNV4 HOA: {notification.title}",
            message=body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[recipient.email],
            fail_silently=False,
        )

    except Exception:
        logger.exception(
            "Failed to email notification %s",
            notification_id,
        )


@receiver(post_save, sender=Notification)
def email_new_notification(sender, instance, created, **kwargs):
    if not created:
        return

    notification_id = instance.pk

    transaction.on_commit(
        lambda: send_notification_email(notification_id)
    )
