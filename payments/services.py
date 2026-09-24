from calendar import monthrange
from decimal import Decimal

from django.utils import timezone

from accounts.models import CustomUser, UserRole
from community.services import notify_user
from activity.models import Activity
from .models import Due, DueType, PaymentSettings



def member_has_debt(member):
    """Return True when the member has unpaid overdue dues."""
    return Due.objects.filter(member=member, is_paid=False).exclude(
        due_date__gte=timezone.localdate()
    ).exists()


def update_member_good_standing(member):
    """
    Keep the stored good-standing flag aligned with dues.
    Tenants inherit risk from their linked homeowner because the account is tied
    to that household/property.
    """
    if not member or member.role == UserRole.ADMIN:
        return

    in_good_standing = member.is_active and member.is_approved and not member_has_debt(member)
    if member.role == UserRole.TENANT and member.linked_homeowner_id:
        homeowner = member.linked_homeowner
        in_good_standing = (
            in_good_standing
            and homeowner.is_active
            and homeowner.is_approved
            and not member_has_debt(homeowner)
        )

    if member.is_in_good_standing != in_good_standing:
        member.is_in_good_standing = in_good_standing
        member.save(update_fields=['is_in_good_standing'])


def refresh_good_standing_for_all_members():
    for member in CustomUser.objects.exclude(role=UserRole.ADMIN):
        update_member_good_standing(member)


def generate_monthly_dues(*, billing_date=None):
    """
    Generate this month's household dues for approved homeowners.
    Billing homeowners avoids charging both an owner and linked tenant for the
    same property.
    """
    billing_date = billing_date or timezone.localdate()
    settings = PaymentSettings.get()
    if not settings.monthly_due_rate_per_sqm:
        return 0, "Set the monthly due rate per sqm before generating dues."

    last_day = monthrange(billing_date.year, billing_date.month)[1]
    due_date = billing_date.replace(day=last_day)
    period_label = billing_date.strftime('%B %Y')
    created = 0

    members = CustomUser.objects.filter(
        role=UserRole.HOMEOWNER,
        is_approved=True,
        is_active=True,
    )

    for member in members:
        lot_size = member.lot_size_sqm or Decimal('0.00')
        if lot_size <= 0:
            continue

        amount = lot_size * settings.monthly_due_rate_per_sqm
        _, was_created = Due.objects.get_or_create(
            member=member,
            due_type=DueType.MONTHLY,
            description=f"Monthly dues for {period_label}",
            defaults={
                'amount': amount,
                'due_date': due_date,
            },
        )
        if was_created:
            created += 1

            Activity.objects.create(
                user=member,
                activity_type='DUES',
                title='Monthly Dues Posted',
                description=(
                    f'Your monthly dues for {period_label} '
                    f'amounting to PHP {amount} have been posted.'
                ),
                status='Unpaid',
            )

            notify_user(
                member,
                "Monthly dues generated",
                f"Your monthly dues for {period_label} have been posted.",
                '/payments/',
            )

    refresh_good_standing_for_all_members()
    return created, f"Generated {created} monthly due(s) for {period_label}."
