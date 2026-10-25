from calendar import monthrange
from datetime import date
from decimal import Decimal

from django.utils import timezone

from accounts.models import CustomUser, UserRole
from community.services import notify_user
from .models import Due, DueType, PaymentSettings


def member_has_debt(member):
    """Return True when the member has unpaid overdue dues."""
    return Due.objects.filter(
        member=member,
        is_paid=False,
        is_archived=False,
    ).exclude(due_date__gte=timezone.localdate()).exists()


def update_member_good_standing(member):
    """Keep good-standing status aligned with the member's overdue dues."""
    if not member or member.role == UserRole.ADMIN:
        return

    in_good_standing = (
        member.is_active
        and member.is_approved
        and not member_has_debt(member)
    )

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
        member.save(update_fields=["is_in_good_standing"])


def refresh_good_standing_for_all_members():
    for member in CustomUser.objects.exclude(role=UserRole.ADMIN):
        update_member_good_standing(member)


def _monthly_description(property_obj, period_label):
    """Build a description that identifies the property and billing period."""
    return (
        f"Monthly dues for {period_label} "
        f"(Block {property_obj.block}, Lot {property_obj.lot})"
    )


def _get_or_create_property_monthly_due(
    *,
    member,
    property_obj,
    period_start,
    description,
    amount,
    due_date,
):
    """
    Reuse a monthly due for the same property and billing month.

    Matching by billing month instead of description prevents duplicate dues
    if the wording of the description changes. Existing records are preserved.
    """
    # First, reuse a due already linked to this property for this billing month.
    existing_due = Due.objects.filter(
        member=member,
        property=property_obj,
        due_type=DueType.MONTHLY,
        due_date__year=period_start.year,
        due_date__month=period_start.month,
    ).order_by("id").first()

    if existing_due:
        return existing_due, False

    # Legacy versions created monthly dues without a Property link.
    # Do not create a second due for the same member/month if one of those
    # legacy records already exists.
    legacy_dues = list(
        Due.objects.filter(
            member=member,
            property__isnull=True,
            due_type=DueType.MONTHLY,
            due_date__year=period_start.year,
            due_date__month=period_start.month,
        ).order_by("id")[:2]
    )

    if legacy_dues:
        active_property_count = member.properties.filter(is_active=True).count()

        # It is safe to migrate a legacy record automatically only when the
        # member has exactly one active property and exactly one legacy due
        # for this month. Keep its paid state and payment links untouched.
        if active_property_count == 1 and len(legacy_dues) == 1:
            legacy_due = legacy_dues[0]
            legacy_due.property = property_obj
            legacy_due.description = description
            legacy_due.save(update_fields=["property", "description"])
            return legacy_due, False

        # Multiple properties or multiple legacy dues make the mapping
        # ambiguous. Do not create another charge on top of the old record.
        # These records need a one-time manual/admin reconciliation.
        return legacy_dues[0], False

    return Due.objects.get_or_create(
        member=member,
        property=property_obj,
        due_type=DueType.MONTHLY,
        due_date=due_date,
        description=description,
        defaults={
            "amount": amount,
            "is_paid": False,
            "is_archived": False,
        },
    )


def generate_monthly_dues(*, billing_date=None):
    """Generate monthly dues for each active property of approved homeowners."""
    billing_date = billing_date or timezone.localdate()
    settings = PaymentSettings.get()
    rate = settings.monthly_due_rate_per_sqm

    if not rate or rate <= 0:
        return 0, "Set the monthly due rate per sqm before generating dues."

    due_day = min(
        settings.monthly_due_day,
        monthrange(billing_date.year, billing_date.month)[1],
    )
    due_date = billing_date.replace(day=due_day)
    period_label = billing_date.strftime("%B %Y")
    created = 0

    homeowners = CustomUser.objects.filter(
        role=UserRole.HOMEOWNER,
        is_approved=True,
        is_active=True,
    ).prefetch_related("properties")

    for homeowner in homeowners:
        properties = homeowner.properties.filter(is_active=True)

        for property_obj in properties:
            # Billing start date belongs to each property, not the homeowner.
            effective_date = property_obj.monthly_dues_effective_date
            if not effective_date or due_date < effective_date:
                continue

            lot_size = property_obj.lot_size_sqm or Decimal("0.00")
            if lot_size <= 0:
                continue

            amount = (lot_size * rate).quantize(Decimal("0.01"))
            description = _monthly_description(property_obj, period_label)

            period_start = date(billing_date.year, billing_date.month, 1)
            _, was_created = _get_or_create_property_monthly_due(
                member=homeowner,
                property_obj=property_obj,
                period_start=period_start,
                description=description,
                amount=amount,
                due_date=due_date,
            )

            if was_created:
                created += 1
                notify_user(
                    homeowner,
                    "Monthly dues generated",
                    (
                        f"Monthly dues for {period_label} have been posted.\n"
                        f"Property: Block {property_obj.block}, "
                        f"Lot {property_obj.lot}\n"
                        f"Amount: PHP {amount:,.2f}\n"
                        f"Due date: {due_date.strftime('%B %d, %Y')}."
                    ),
                    "/payments/",
                )

    refresh_good_standing_for_all_members()
    return created, f"Generated {created} monthly due(s) for {period_label}."


def generate_future_monthly_dues_for_member(member, *, months=24):
    """Create future monthly dues without overwriting existing dues."""
    if (
        not member
        or member.role != UserRole.HOMEOWNER
        or not member.is_approved
        or not member.is_active
        or months <= 0
    ):
        return 0

    settings = PaymentSettings.get()
    rate = settings.monthly_due_rate_per_sqm

    if not rate or rate <= 0:
        return 0

    months = min(int(months), 24)
    today = timezone.localdate()
    year, month = today.year, today.month
    created = 0

    properties = member.properties.filter(is_active=True)

    for property_obj in properties:
        # Each property has its own billing start date.
        effective_date = property_obj.monthly_dues_effective_date
        if not effective_date:
            continue

        lot_size = property_obj.lot_size_sqm or Decimal("0.00")
        if lot_size <= 0:
            continue

        for _ in range(months):
            month += 1
            if month > 12:
                month = 1
                year += 1

            period_start = date(year, month, 1)
            period_label = period_start.strftime("%B %Y")
            due_day = min(
                settings.monthly_due_day,
                monthrange(year, month)[1],
            )
            due_date = date(year, month, due_day)

            # Skip future dues whose due date is before the admin-set date.
            if due_date < effective_date:
                continue

            amount = (lot_size * rate).quantize(Decimal("0.01"))
            description = _monthly_description(property_obj, period_label)

            _, was_created = _get_or_create_property_monthly_due(
                member=member,
                property_obj=property_obj,
                period_start=period_start,
                description=description,
                amount=amount,
                due_date=due_date,
            )

            if was_created:
                created += 1

        # Reset the calendar for the next property.
        year, month = today.year, today.month

    return created


def update_unpaid_monthly_dues():
    """Recalculate only unpaid monthly dues with a confirmed property link."""
    settings = PaymentSettings.get()
    rate = settings.monthly_due_rate_per_sqm

    if not rate or rate <= 0:
        return 0

    updated_count = 0

    dues = (
        Due.objects.filter(
            due_type=DueType.MONTHLY,
            is_paid=False,
            is_archived=False,
            property__isnull=False,
            member__role=UserRole.HOMEOWNER,
        )
        .select_related("member", "property")
    )

    for due in dues:
        property_obj = due.property
        lot_size = property_obj.lot_size_sqm or Decimal("0.00")

        if lot_size <= 0 or not property_obj.is_active:
            continue

        # Do not alter a record whose billing period predates this property's
        # configured effective date. Paid dues are excluded by the queryset.
        effective_date = property_obj.monthly_dues_effective_date
        if effective_date and due.due_date < effective_date:
            continue

        new_amount = (lot_size * rate).quantize(Decimal("0.01"))
        due_day = min(
            settings.monthly_due_day,
            monthrange(due.due_date.year, due.due_date.month)[1],
        )
        new_due_date = due.due_date.replace(day=due_day)

        amount_changed = due.amount != new_amount
        date_changed = due.due_date != new_due_date

        if not amount_changed and not date_changed:
            continue

        due.amount = new_amount
        due.due_date = new_due_date
        due.save(update_fields=["amount", "due_date"])
        updated_count += 1

        notify_user(
            due.member,
            "Monthly dues updated",
            (
                "Your unpaid monthly dues have been updated.\n\n"
                f"Property: Block {property_obj.block}, Lot {property_obj.lot}\n"
                f"New amount: PHP {new_amount:,.2f}\n"
                f"New due date: {new_due_date.strftime('%B %d, %Y')}"
            ),
            "/payments/",
        )

    refresh_good_standing_for_all_members()
    return updated_count

def reconcile_monthly_dues_for_property(property_obj):
    """
    Reconcile unpaid monthly dues after an admin changes this property's
    effective date. Remove only obsolete unpaid dues that have no payment
    records or PayMongo transaction references; preserve all financial history.
    """
    from django.db import transaction
    from .models import Payment, PayMongoTransaction

    effective_date = property_obj.monthly_dues_effective_date
    if not effective_date:
        return 0

    obsolete_dues = Due.objects.filter(
        member=property_obj.homeowner,
        property=property_obj,
        due_type=DueType.MONTHLY,
        is_paid=False,
        due_date__lt=effective_date,
    ).order_by("id")

    removed = 0
    with transaction.atomic():
        for due in obsolete_dues.select_for_update():
            # Never delete dues connected to any payment/checkout transaction.
            if Payment.objects.filter(due=due).exists():
                continue
            if PayMongoTransaction.objects.filter(due=due).exists():
                continue
            if due.covered_paymongo_transactions.exists():
                continue

            due.delete()
            removed += 1

    return removed
