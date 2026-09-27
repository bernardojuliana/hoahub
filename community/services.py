from .models import Notification


def notify_user(user, title, message, url=''):
    if not user or not getattr(user, 'pk', None):
        return None
    return Notification.objects.create(
        recipient=user,
        title=title,
        message=message,
        url=url,
    )


def notify_admins(title, message, url=''):
    from accounts.models import CustomUser, UserRole

    admins = CustomUser.objects.filter(role=UserRole.ADMIN, is_active=True)
    return [notify_user(admin, title, message, url) for admin in admins]

def notify_asset_return_due():
    from django.utils import timezone
    from assets.models import BorrowRequest, BorrowStatus

    today = timezone.localdate()

    requests = BorrowRequest.objects.filter(
        status=BorrowStatus.APPROVED,
        return_date__lte=today
    ).select_related(
        'member',
        'asset'
    )

    for borrow_request in requests:
        member_name = (
            borrow_request.member.get_full_name()
            or borrow_request.member.username
        )

        asset_name = borrow_request.asset.name

        if borrow_request.return_date == today:
            title = "Asset return due"
            message = (
                f"{member_name}'s {asset_name} "
                f"is due for return today."
            )
        else:
            title = "Asset return overdue"
            message = (
                f"{member_name}'s {asset_name} "
                f"was due for return on "
                f"{borrow_request.return_date.strftime('%b %d, %Y')}."
            )

        # Prevent duplicate notifications
        already_notified = Notification.objects.filter(
            title=title,
            message=message,
            url='/assets/admin/borrow-requests/'
        ).exists()

        if not already_notified:
            notify_admins(
                title,
                message,
                '/assets/admin/borrow-requests/'
            )
