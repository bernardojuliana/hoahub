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
