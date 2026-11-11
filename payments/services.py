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
    """Generate monthly dues for approved homeowners and tenants.

    Homeowners are billed per active property using the homeowner amount.
    Tenants are billed directly using the amount configured by the admin in
    Payment Settings and their own monthly_dues_effective_date.
    """
    billing_date = billing_date or timezone.localdate()
    settings_obj = PaymentSettings.get()
    period_label = billing_date.strftime("%B %Y")
    created_homeowners = 0

    homeowner_amount = settings_obj.monthly_due_amount
    if homeowner_amount is not None and homeowner_amount > 0:
        due_day = min(
            settings_obj.monthly_due_day,
            monthrange(billing_date.year, billing_date.month)[1],
        )
        due_date = billing_date.replace(day=due_day)

        homeowners = CustomUser.objects.filter(
            role=UserRole.HOMEOWNER,
            is_approved=True,
            is_active=True,
        ).prefetch_related("properties")

        for homeowner in homeowners:
            properties = homeowner.properties.filter(is_active=True)

            for property_obj in properties:
                effective_date = property_obj.monthly_dues_effective_date
                if not effective_date or due_date < effective_date:
                    continue

                amount = Decimal(str(homeowner_amount)).quantize(Decimal("0.01"))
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
                    created_homeowners += 1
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

    # Tenant billing reads monthly_tenant_due_amount from Payment Settings.
    # If the admin has not configured a positive amount, the tenant generator
    # safely returns without creating any dues.
    created_tenants, _tenant_message = generate_tenant_monthly_dues(
        billing_date=billing_date
    )

    refresh_good_standing_for_all_members()
    total_created = created_homeowners + created_tenants
    return total_created, (
        f"Generated {total_created} monthly due(s) for {period_label} "
        f"({created_homeowners} homeowner/property, {created_tenants} tenant)."
    )


def generate_future_monthly_dues_for_member(member, *, months=24):
    """Create fixed-amount future monthly dues without overwriting existing dues."""
    if (
        not member
        or member.role != UserRole.HOMEOWNER
        or not member.is_approved
        or not member.is_active
        or months <= 0
    ):
        return 0

    settings = PaymentSettings.get()
    amount = settings.monthly_due_amount

    if not amount or amount <= 0:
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

            amount = Decimal(amount).quantize(Decimal("0.01"))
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
    """Bulk-update unpaid monthly dues for homeowners to the homeowner amount."""
    settings_obj = PaymentSettings.get()
    amount = settings_obj.monthly_due_amount
    if amount is None or amount <= 0:
        return 0
    new_amount = Decimal(str(amount)).quantize(Decimal("0.01"))
    return Due.objects.filter(
        due_type=DueType.MONTHLY,
        is_paid=False,
        is_archived=False,
        member__role=UserRole.HOMEOWNER,
    ).exclude(amount=new_amount).update(amount=new_amount)


def update_unpaid_tenant_monthly_dues():
    """Bulk-update unpaid monthly dues for tenants to the tenant amount."""
    settings_obj = PaymentSettings.get()
    amount = settings_obj.monthly_tenant_due_amount
    if amount is None or amount <= 0:
        return 0
    new_amount = Decimal(str(amount)).quantize(Decimal("0.01"))
    return Due.objects.filter(
        due_type=DueType.MONTHLY,
        is_paid=False,
        is_archived=False,
        member__role=UserRole.TENANT,
    ).exclude(amount=new_amount).update(amount=new_amount)


def generate_tenant_monthly_dues(*, billing_date=None, member=None):
    """Generate fixed-amount monthly dues for approved tenants for the billing month.

    When member is supplied, generate only for that tenant.
    """
    billing_date = billing_date or timezone.localdate()
    settings_obj = PaymentSettings.get()
    amount = Decimal(str(settings_obj.monthly_tenant_due_amount or 0)).quantize(Decimal("0.01"))

    if amount <= 0:
        return 0, "Set the fixed monthly tenant dues amount before generating tenant dues."

    due_day = min(
        settings_obj.monthly_due_day,
        monthrange(billing_date.year, billing_date.month)[1],
    )
    due_date = billing_date.replace(day=due_day)
    period_label = billing_date.strftime("%B %Y")
    created = 0

    tenants = CustomUser.objects.filter(
        role=UserRole.TENANT,
        is_approved=True,
        is_active=True,
    )
    if member is not None:
        tenants = tenants.filter(pk=member.pk)

    for tenant in tenants:
        if not tenant.tenant_effective_date or due_date < tenant.tenant_effective_date:
            continue

        already_billed = Due.objects.filter(
            member=tenant,
            due_type=DueType.MONTHLY,
            due_date__year=billing_date.year,
            due_date__month=billing_date.month,
        ).exists()
        if already_billed:
            continue

        unit = (
            f"Block {tenant.block}, Lot {tenant.lot}"
            if tenant.block or tenant.lot
            else "unit not specified"
        )
        Due.objects.create(
            member=tenant,
            property=None,
            due_type=DueType.MONTHLY,
            amount=amount,
            due_date=due_date,
            description=f"Monthly dues for {period_label} (Tenant, {unit})",
            is_paid=False,
            is_archived=False,
        )
        created += 1
        notify_user(
            tenant,
            "Monthly dues generated",
            (
                f"Monthly dues for {period_label} have been posted.\n"
                f"Amount: PHP {amount:,.2f}\n"
                f"Due date: {due_date.strftime('%B %d, %Y')}."
            ),
            "/payments/",
        )

    refresh_good_standing_for_all_members()
    return created, f"Generated {created} tenant monthly due(s) for {period_label}."


def generate_future_tenant_monthly_dues(member, *, months=24):
    """Create fixed-amount future monthly dues for a tenant without overwriting existing ones."""
    if (
        not member
        or member.role != UserRole.TENANT
        or not member.is_approved
        or not member.is_active
        or not member.tenant_effective_date
        or months <= 0
    ):
        return 0

    settings_obj = PaymentSettings.get()
    amount = Decimal(str(settings_obj.monthly_tenant_due_amount or 0)).quantize(Decimal("0.01"))
    if amount <= 0:
        return 0

    unit = (
        f"Block {member.block}, Lot {member.lot}"
        if member.block or member.lot
        else "unit not specified"
    )
    today = timezone.localdate()
    created = 0

    # Start from next month, matching how homeowner future dues are generated.
    for i in range(1, min(int(months), 24) + 1):
        idx = today.month - 1 + i
        year = today.year + idx // 12
        month = idx % 12 + 1

        due_day = min(settings_obj.monthly_due_day, monthrange(year, month)[1])
        due_date = date(year, month, due_day)
        if due_date < member.tenant_effective_date:
            continue

        already_billed = Due.objects.filter(
            member=member,
            due_type=DueType.MONTHLY,
            due_date__year=year,
            due_date__month=month,
        ).exists()
        if already_billed:
            continue

        Due.objects.create(
            member=member,
            property=None,
            due_type=DueType.MONTHLY,
            amount=amount,
            due_date=due_date,
            description=f"Monthly dues for {date(year, month, 1):%B %Y} (Tenant, {unit})",
            is_paid=False,
            is_archived=False,
        )
        created += 1

    return created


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