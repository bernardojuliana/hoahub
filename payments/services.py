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
    Billing homeowners avoids charging both an owner and linked tenant
    for the same property.
    """
    billing_date = billing_date or timezone.localdate()
    settings = PaymentSettings.get()

    if not settings.monthly_due_rate_per_sqm:
        return 0, "Set the monthly due rate per sqm before generating dues."

    # Use admin-configured due day.
    # monthly_due_day is limited to 1-28 in the model, so it is always valid.
    due_day = settings.monthly_due_day

    due_date = billing_date.replace(day=due_day)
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

            notify_user(
                member,
                "Monthly dues generated",
                (
                    f"Your monthly dues for {period_label} have been posted. "
                    f"Amount: PHP {amount:,.2f}. "
                    f"Due date: {due_date.strftime('%B %d, %Y')}."
                ),
                '/payments/',
            )

    refresh_good_standing_for_all_members()

    return created, f"Generated {created} monthly due(s) for {period_label}."


def update_unpaid_monthly_dues():
    """
    Update existing unpaid monthly dues after the admin changes
    the monthly rate or due date.

    IMPORTANT:
    - Only MONTHLY dues are affected.
    - Only UNPAID dues are affected.
    - PAID dues are never changed.
    """

    settings = PaymentSettings.get()
    updated_count = 0

    unpaid_monthly_dues = (
        Due.objects
        .filter(
            due_type=DueType.MONTHLY,
            is_paid=False,
        )
        .select_related('member')
    )

    for due in unpaid_monthly_dues:
        member = due.member

        # Only homeowner monthly dues should be recalculated.
        if member.role != UserRole.HOMEOWNER:
            continue

        lot_size = member.lot_size_sqm or Decimal('0.00')

        if lot_size <= 0:
            continue

        new_amount = lot_size * settings.monthly_due_rate_per_sqm

        # Keep the MONTH and YEAR of the existing monthly due.
        # Only change the day according to Payment Settings.
        max_day = monthrange(
            due.due_date.year,
            due.due_date.month
        )[1]

        due_day = min(settings.monthly_due_day, max_day)

        new_due_date = due.due_date.replace(day=due_day)

        amount_changed = due.amount != new_amount
        date_changed = due.due_date != new_due_date

        if not amount_changed and not date_changed:
            continue

        due.amount = new_amount
        due.due_date = new_due_date

        due.save(
            update_fields=[
                'amount',
                'due_date',
            ]
        )

        updated_count += 1

        notify_user(
            member,
            "Monthly dues updated",
            (
                f"Your monthly dues have been updated.\n\n"
                f"New amount: PHP {new_amount:,.2f}\n"
                f"New due date: {new_due_date.strftime('%B %d, %Y')}\n\n"
                f"This update applies to your unpaid monthly dues."
            ),
            '/payments/',
        )

    refresh_good_standing_for_all_members()

    return updated_count