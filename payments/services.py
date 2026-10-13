from calendar import monthrange
from datetime import date
from decimal import Decimal

from django.utils import timezone

from accounts.models import CustomUser, UserRole
from community.services import notify_user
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



def generate_future_monthly_dues_for_member(member, *, months=24):
    """Ensure a homeowner has the next ``months`` monthly dues for advance payment.

    This affects only the requested member and does not send notifications.
    Existing records (including paid or archived records) are never overwritten.
    """
    if (
        not member
        or member.role != UserRole.HOMEOWNER
        or not member.is_approved
        or not member.is_active
    ):
        return 0

    settings = PaymentSettings.get()
    rate = settings.monthly_due_rate_per_sqm
    lot_size = member.lot_size_sqm or Decimal('0.00')
    if not rate or lot_size <= 0 or months <= 0:
        return 0

    # Advance payment is limited to a maximum of 24 future monthly periods.
    months = min(int(months), 24)

    today = timezone.localdate()
    periods = []
    year, month = today.year, today.month

    for _ in range(months):
        month += 1
        if month > 12:
            month = 1
            year += 1

        period_start = date(year, month, 1)
        period_label = period_start.strftime('%B %Y')
        due_day = min(settings.monthly_due_day, monthrange(year, month)[1])
        due_date = date(year, month, due_day)
        amount = (lot_size * rate).quantize(Decimal('0.01'))

        periods.append({
            'description': f"Monthly dues for {period_label}",
            'amount': amount,
            'due_date': due_date,
        })

    # Fetch existing periods in one query rather than one get_or_create per month.
    descriptions = [period['description'] for period in periods]
    existing_descriptions = set(
        Due.objects.filter(
            member=member,
            due_type=DueType.MONTHLY,
            description__in=descriptions,
        ).values_list('description', flat=True)
    )

    created = 0
    for period in periods:
        if period['description'] in existing_descriptions:
            continue

        # Use create() rather than bulk_create() so normal model save behavior
        # remains intact, while avoiding get_or_create() checks for every month.
        Due.objects.create(
            member=member,
            due_type=DueType.MONTHLY,
            description=period['description'],
            amount=period['amount'],
            due_date=period['due_date'],
            is_paid=False,
            is_archived=False,
        )
        created += 1

    return created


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