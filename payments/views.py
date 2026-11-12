"""
FILE: payments/views.py
WHAT IT IS: View functions for the payments app
WHAT IT DOES: Handles dues management, payment submission, and admin verification
WHY IT EXISTS: Each URL needs a view to process the request and return a response.

Views defined here:
  --- Member views ---
  my_payments          → member sees their dues and payment history

  --- Admin views ---
  admin_dues_list      → admin sees all dues across all members
  admin_due_create     → admin creates a new due for a member
  admin_due_archive    → admin archives a due
  admin_due_restore    → admin restores an archived due
  admin_payments_list  → admin sees all submitted payments
"""

from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.utils import timezone
from django.core.paginator import Paginator
from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.db import models, transaction
import json
from collections import defaultdict
import hmac
import hashlib
import logging
import requests
import re
from decimal import Decimal, InvalidOperation

from activity.models import Activity
from bookings.models import Booking, BookingStatus
from bookings.views import get_booking_refund_target

from .models import Due, DueType, PayMongoTransaction, PayMongoTransactionStatus, Payment, PaymentStatus, PaymentSettings, AdditionalFeeRefund
from assets.models import BorrowRequest,BorrowStatus, FeeStatus
from .forms import DueForm, AdditionalHOAFeeForm, PaymentSettingsForm
from .services import (
    generate_monthly_dues,
    generate_tenant_monthly_dues,
    generate_future_monthly_dues_for_member,
    generate_future_tenant_monthly_dues,
    update_unpaid_monthly_dues,
    update_unpaid_tenant_monthly_dues,
    update_member_good_standing,
    refresh_good_standing_for_all_members,
)
from accounts.models import UserRole, CustomUser
from community.services import notify_admins, notify_user


logger = logging.getLogger(__name__)


# --- SECTION: Helper — Admin Access Check ---

def admin_required(view_func):
    """Decorator to restrict a view to ADMIN role users only."""
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('accounts:login')
        if request.user.role != UserRole.ADMIN:
            messages.error(request, "You do not have permission to access that page.")
            return redirect('dashboard:home')
        return view_func(request, *args, **kwargs)
    wrapper.__name__ = view_func.__name__
    return wrapper

def auto_generate_monthly_dues():
    """
    Automatically generate monthly dues for homeowners and tenants when
    the configured Monthly Due Day is reached.
    """
    today = timezone.localdate()
    settings_obj = PaymentSettings.get()

    # Only generate on the configured day.
    if today.day != settings_obj.monthly_due_day:
        return

    generate_monthly_dues(billing_date=today)
    generate_tenant_monthly_dues(billing_date=today)


# --- SECTION: Helper — Refund Details ---
# Purpose: One place that finds refund details for a due, whether it is an
# Other HOA fee, an asset security deposit, or a facility booking deposit.

def _choice_label(obj, field):
    """Return get_<field>_display() when it exists, otherwise the raw value."""
    getter = getattr(obj, f"get_{field}_display", None)
    return getter() if callable(getter) else (getattr(obj, field, "") or "")


def _refund_dict(status, amount, method, reference, date, remarks, status_code=None, paymongo_refund_id=""):
    return {
        "status": status,                                   # label, for display
        "status_code": status_code or str(status).upper(),  # raw code, for comparisons
        "amount": amount,
        "method": method,
        "reference": reference,
        "date": date,
        "refunded_at": date,
        "remarks": remarks,
        # The submissions template also reads this key, so it must always exist.
        "paymongo_refund_id": paymongo_refund_id or "",
    }


def get_refund_info(due, member, payment=None):
    """Return one normalized refund dict for a due, or None when there is no refund."""
    if not due:
        return None
    try:
        description = (due.description or "").strip()

        # 1) Other HOA fee refund (pending or completed)
        fee_qs = AdditionalFeeRefund.objects.filter(due=due).order_by("-id")
        fee_refund = fee_qs.filter(payment=payment).first() if payment else None
        fee_refund = fee_refund or fee_qs.first()
        if fee_refund:
            return _refund_dict(
                _choice_label(fee_refund, "status"),
                fee_refund.amount,
                _choice_label(fee_refund, "method"),
                fee_refund.reference or fee_refund.paymongo_refund_id or "",
                fee_refund.refunded_at,
                fee_refund.remarks or "",
                status_code=fee_refund.status,
                paymongo_refund_id=fee_refund.paymongo_refund_id,
            )

        # 2) Asset security deposit
        m = re.search(r"Borrow Request #(\d+)", description)
        if m:
            br = BorrowRequest.objects.filter(
                id=int(m.group(1)),
                member=member,
            ).first()
            # Treat the deposit as refunded if ANY of the refund markers is set,
            # because the asset module may record a return in different ways.
            if br and (
                br.fee_status in [FeeStatus.RETURNED, FeeStatus.REFUNDED]
                or br.deposit_returned_at
                or br.deposit_return_reference
            ):
                return _refund_dict(
                    "Refunded",
                    br.fee_amount,
                    br.deposit_return_method or "",
                    br.deposit_return_reference or "",
                    br.deposit_returned_at,
                    br.deposit_return_remarks or "",
                )
            logger.info(
                "Asset refund not shown for due %s: borrow request found=%s, "
                "fee_status=%s, deposit_returned_at=%s, deposit_return_reference=%s",
                due.id,
                bool(br),
                getattr(br, "fee_status", None),
                getattr(br, "deposit_returned_at", None),
                getattr(br, "deposit_return_reference", None),
            )

        # 3) Facility booking deposit
        m = re.match(
            r"^Facility booking: (.+?) on (\d{4}-\d{2}-\d{2}) \((.+?)\)$",
            description,
        )
        if m:
            name, date_str, time_str = m.groups()
            wanted = re.sub(r"\s+", " ", time_str.strip())
            bookings = (
                Booking.objects
                .filter(
                    member=member,
                    amenity__name=name.strip(),
                    booking_date=date_str,
                    deposit_status__in=["RETURNED", "REFUNDED"],
                    deposit_returned_at__isnull=False,
                )
                .select_related("amenity")
                .order_by("-id")
            )
            for b in bookings:
                if re.sub(r"\s+", " ", b.time_range_display().strip()) == wanted:
                    amount = (
                        b.deposit_refunded_amount
                        if b.deposit_refunded_amount is not None
                        else get_booking_refund_target(b)
                    )
                    return _refund_dict(
                        "Refunded",
                        amount,
                        b.deposit_return_method or "",
                        b.deposit_return_reference or "",
                        b.deposit_returned_at,
                        b.deposit_return_remarks or "",
                    )
    except Exception:
        # A display problem should never turn a whole admin page into a 500.
        logger.exception("Refund info failed for due %s", getattr(due, "id", None))
    return None


# ============================================================
# MEMBER VIEWS
# ============================================================

# --- SECTION: Member — My Payments ---
# Purpose: Member views all their dues and past payment submissions.

@login_required
def my_payments(request):
    """
    Shows the logged-in member's dues, payment history, and completed
    security-deposit refunds for both assets and amenity bookings.
    """

    user = request.user
    show_archived = request.GET.get('view') == 'archived'

    if not show_archived:
        auto_generate_monthly_dues()
        generate_future_monthly_dues_for_member(user, months=24)
        generate_future_tenant_monthly_dues(user, months=24)

        # ---------------------------------------------------------
        # REMOVE OLD UNPAID DUES FOR CANCELLED AMENITY BOOKINGS
        # ---------------------------------------------------------

        cancelled_bookings = (
            Booking.objects
            .filter(
                member=user,
                status='CANCELLED',
            )
            .select_related('amenity')
        )

        # Build matching descriptions in memory, then fetch stale dues in one query.
        cancelled_booking_descriptions = [
            (
                f"Facility booking: {booking.amenity.name} "
                f"on {booking.booking_date} "
                f"({booking.time_range_display()})"
            )
            for booking in cancelled_bookings
        ]

        if cancelled_booking_descriptions:
            stale_due_ids = list(
                Due.objects.filter(
                    member=user,
                    due_type=DueType.AMENITY,
                    description__in=cancelled_booking_descriptions,
                    is_paid=False,
                ).values_list('id', flat=True)
            )

            if stale_due_ids:
                PayMongoTransaction.objects.filter(
                    due_id__in=stale_due_ids,
                    member=user,
                    status=PayMongoTransactionStatus.PENDING,
                ).update(status=PayMongoTransactionStatus.CANCELLED)

                Due.objects.filter(
                    id__in=stale_due_ids,
                    member=user,
                    is_paid=False,
                ).delete()

        unpaid_dues = (
            Due.objects
            .filter(
                member=user,
                is_paid=False,
                is_archived=False,
            )
            .prefetch_related('payments')
            .order_by('due_date')
        )
    else:
        unpaid_dues = Due.objects.none()
    
    paid_dues_queryset = (
        Due.objects
        .filter(
            member=user,
            is_paid=True,
            is_archived=show_archived,
        )
        .order_by('-due_date')
    )
    # Process and render only 25 paid dues at a time. This avoids loading and
    # attaching refund details to every archived payment on every page load.
    paid_dues_paginator = Paginator(paid_dues_queryset, 25)
    paid_dues = paid_dues_paginator.get_page(request.GET.get('due_page'))

    payment_history = (
        Payment.objects
        .filter(
            member=user,
            due__is_archived=show_archived,
        )
        .select_related('due')
        .order_by('-date_submitted')
    )


    payment_paginator = Paginator(payment_history, 10)
    payment_page_number = request.GET.get('payment_page')
    payment_history = payment_paginator.get_page(payment_page_number)
    is_delinquent = unpaid_dues.filter(
        due_date__lt=timezone.localdate()
    ).exists()

    # ---------------------------------------------------------
    # REFUND DETAILS (current page only)
    # Covers Other HOA fees, asset deposits, and facility deposits.
    # ---------------------------------------------------------
    for due in paid_dues:
        due.refund_info = get_refund_info(due, user)

    # Expose any pending PayMongo checkout on My Payments so the member
    # has a visible way to continue a checkout after returning from PayMongo.
    pending_paymongo_by_due = {}
    if not show_archived:
        pending_paymongo_transactions = (
            PayMongoTransaction.objects
            .filter(
                member=user,
                status=PayMongoTransactionStatus.PENDING,
                checkout_url__isnull=False,
            )
            .exclude(checkout_url='')
            .prefetch_related('covered_dues')
            .order_by('-date_created')
        )
        for paymongo_tx in pending_paymongo_transactions:
            covered = list(paymongo_tx.covered_dues.all())
            if not covered:
                covered = [paymongo_tx.due]
            for covered_due in covered:
                # Prefer the newest pending checkout if a legacy duplicate exists.
                pending_paymongo_by_due.setdefault(covered_due.id, paymongo_tx)

        for due in unpaid_dues:
            due.pending_paymongo_transaction = pending_paymongo_by_due.get(due.id)

        update_member_good_standing(user)

    return render(
        request,
        'payments/my_payments.html',
        {
            'unpaid_dues': unpaid_dues,
            'paid_dues': paid_dues,
            'paid_dues_paginator': paid_dues_paginator,
            'payment_history': payment_history,
            'is_delinquent': is_delinquent,
            'show_archived': show_archived,
            'pending_paymongo_by_due': pending_paymongo_by_due,
        }
    )
    

@login_required
def archive_paid_due(request):
    if request.method != 'POST':
        return redirect('payments:my_payments')

    due_ids = request.POST.getlist('due_ids')

    if not due_ids:
        messages.warning(request, "Select at least one payment to archive.")
        return redirect('payments:my_payments')

    updated = Due.objects.filter(
        id__in=due_ids,
        member=request.user,
        is_paid=True,
        is_archived=False,
    ).update(is_archived=True)

    if updated:
        messages.success(request, f"{updated} payment(s) archived.")
    else:
        messages.warning(request, "No eligible payments were selected.")

    return redirect(
        f"{reverse('payments:my_payments')}?view=archived"
    )


@login_required
def restore_paid_due(request):
    if request.method != 'POST':
        return redirect('payments:my_payments')

    due_ids = request.POST.getlist('due_ids')

    if not due_ids:
        messages.warning(request, "Select at least one payment to restore.")
        return redirect(
            f"{reverse('payments:my_payments')}?view=archived"
        )

    updated = Due.objects.filter(
        id__in=due_ids,
        member=request.user,
        is_paid=True,
        is_archived=True,
    ).update(is_archived=False)

    if updated:
        messages.success(request, f"{updated} payment(s) restored.")
    else:
        messages.warning(request, "No eligible payments were selected.")

    return redirect(
        f"{reverse('payments:my_payments')}?view=archived"
    )


# ============================================================
# PAYMONGO VIEWS
# ============================================================

@login_required
def paymongo_checkout(request, due_id):
    """
    Creates a PayMongo Checkout Session for a member's unpaid due
    and redirects the member to PayMongo's hosted checkout page.

    IMPORTANT:
    Payment is NOT marked as paid here.
    The PayMongo webhook will be the source of truth later.
    """

    # Make sure this due belongs to the logged-in member
    due = get_object_or_404(
        Due,
        id=due_id,
        member=request.user,
        is_paid=False
    )

    # Make sure the secret key exists
    if not settings.PAYMONGO_SECRET_KEY:
        messages.error(
            request,
            "PayMongo is not configured. Please contact the administrator."
        )
        return redirect('payments:my_payments')

    # Check if there is already a pending PayMongo transaction
    existing_transaction = PayMongoTransaction.objects.filter(
        due=due,
        member=request.user,
        status=PayMongoTransactionStatus.PENDING
    ).order_by('-date_created').first()

    # Verify and reuse an existing checkout instead of creating duplicates.
    if existing_transaction:
        if not existing_transaction.checkout_session_id:
            messages.error(request, "The previous PayMongo checkout cannot be verified yet. Please try again later.")
            return redirect('payments:my_payments')
        try:
            verify_response = requests.get(
                f"https://api.paymongo.com/v1/checkout_sessions/{existing_transaction.checkout_session_id}",
                auth=(settings.PAYMONGO_SECRET_KEY, ""),
                timeout=15,
            )
            verify_data = verify_response.json() if verify_response.content else {}
        except (requests.RequestException, ValueError):
            messages.error(request, "We couldn't verify your previous PayMongo checkout. Please try again shortly.")
            return redirect('payments:my_payments')

        if verify_response.status_code >= 400:
            messages.error(request, "We couldn't verify your previous PayMongo checkout. Please try again later.")
            return redirect('payments:my_payments')

        session_status = str(
            verify_data.get('data', {}).get('attributes', {}).get('status', '')
        ).strip().lower()
        if session_status == 'active' and existing_transaction.checkout_url:
            return redirect(existing_transaction.checkout_url)
        if session_status in {'expired', 'cancelled', 'canceled'}:
            existing_transaction.status = PayMongoTransactionStatus.CANCELLED
            existing_transaction.save(update_fields=['status'])
        else:
            messages.error(request, "The previous checkout has not been confirmed as expired. Please try again after checking its status.")
            return redirect('payments:my_payments')

    # Convert PHP amount to centavos
    amount_in_centavos = int(
        due.amount * 100
    )

    # PayMongo Checkout Session request
    payload = {
        "data": {
            "attributes": {
                "line_items": [
                    {
                        "currency": "PHP",
                        "amount": amount_in_centavos,
                        "name": (due.get_fee_name_display() if due.is_additional_fee else due.get_due_type_display()),
                        "quantity": 1
                    }
                ],
                "payment_method_types": [
                    "card",
                    "gcash",
                    "grab_pay",
                    "paymaya"
                ],
                "description": (
                    due.description
                    or f"{due.get_due_type_display()} payment"
                ),
                "success_url": "https://www.delnaciavillage.com/payments/payment/success/",
                "cancel_url": "https://www.delnaciavillage.com/payments/payment/cancel/",
                "metadata": {
                    "due_id": str(due.id),
                    "member_id": str(request.user.id)
                }
            }
        }
    }

    try:
        response = requests.post(
            "https://api.paymongo.com/v1/checkout_sessions",
            auth=(settings.PAYMONGO_SECRET_KEY, ""),
            json=payload,
            timeout=30
        )

        response_data = response.json()

    except requests.RequestException:
        messages.error(
            request,
            "Unable to connect to PayMongo. Please try again."
        )
        return redirect('payments:my_payments')

    except ValueError:
        messages.error(
            request,
            "PayMongo returned an invalid response. Please try again."
        )
        return redirect('payments:my_payments')

    # PayMongo returned an error
    if response.status_code >= 400:
        error_message = (
            response_data
            .get("errors", [{}])[0]
            .get("detail", "PayMongo could not create the checkout.")
        )

        messages.error(request, error_message)

        return redirect('payments:my_payments')

    # Get the Checkout Session
    checkout_data = response_data.get("data", {})
    checkout_id = checkout_data.get("id")
    checkout_attributes = checkout_data.get("attributes", {})
    checkout_url = checkout_attributes.get("checkout_url")

    if not checkout_id or not checkout_url:
        messages.error(
            request,
            "PayMongo did not return a checkout URL."
        )
        return redirect('payments:my_payments')

    # Save the transaction in our database
    PayMongoTransaction.objects.create(
        due=due,
        member=request.user,
        checkout_session_id=checkout_id,
        amount=due.amount,
        status=PayMongoTransactionStatus.PENDING,
        checkout_url=checkout_url
    )

    # Redirect member to PayMongo
    return redirect(checkout_url)

@login_required
def paymongo_advance_checkout(request):
    """Create one PayMongo checkout for selected unpaid monthly dues."""

    if request.method != "POST":
        return redirect("payments:my_payments")

    if not settings.PAYMONGO_SECRET_KEY:
        messages.error(
            request,
            "PayMongo is not configured. Please contact the administrator."
        )
        return redirect("payments:my_payments")

    # Continue Payment buttons identify the exact existing advance checkout.
    # Rebuild its covered-due selection server-side instead of trusting the browser.
    continue_transaction_id = request.POST.get("continue_transaction_id")
    if continue_transaction_id:
        try:
            continue_transaction_id = int(continue_transaction_id)
        except (TypeError, ValueError):
            messages.error(request, "Invalid PayMongo checkout reference.")
            return redirect("payments:my_payments")

        continue_transaction = get_object_or_404(
            PayMongoTransaction,
            id=continue_transaction_id,
            member=request.user,
            status=PayMongoTransactionStatus.PENDING,
        )
        due_ids = list(
            continue_transaction.covered_dues.values_list("id", flat=True)
        )
        if not due_ids:
            messages.error(request, "This checkout is not an advance monthly-dues payment.")
            return redirect("payments:my_payments")
    else:
        due_ids = request.POST.getlist("due_ids")

    if not due_ids:
        messages.error(request, "Please select at least one monthly due.")
        return redirect("payments:my_payments")

    # Only allow unpaid monthly dues belonging to the logged-in member.
    dues = list(
        Due.objects.filter(
            id__in=due_ids,
            member=request.user,
            due_type=DueType.MONTHLY,
            is_paid=False,
            is_archived=False,
        ).order_by("due_date")
    )

    # Reject invalid IDs, duplicate selections, or dues not eligible for payment.
    if len(dues) != len(set(due_ids)) or len(dues) != len(due_ids):
        messages.error(
            request,
            "Some selected dues are invalid or are no longer available."
        )
        return redirect("payments:my_payments")

    
    if not dues:
        messages.error(request, "No eligible monthly dues were selected.")
        return redirect("payments:my_payments")

    # Server-side rule: selected dues must include every earlier unpaid,
    # unarchived monthly due. This prevents skipping a month by altering POST data.
    earliest_unpaid_dues = list(
        Due.objects.filter(
            member=request.user,
            due_type=DueType.MONTHLY,
            is_paid=False,
            is_archived=False,
        ).order_by("due_date", "id")[:len(dues)]
    )
    selected_ids = {due.id for due in dues}
    required_ids = {due.id for due in earliest_unpaid_dues}
    if selected_ids != required_ids or len(earliest_unpaid_dues) != len(dues):
        messages.error(
            request,
            "Please select the monthly dues from the earliest unpaid month onward. "
            "Earlier unpaid months must be included before later months."
        )
        return redirect("payments:my_payments")

    # Enforce the maximum advance-payment period on the server.
    # The UI may offer months or years, but no checkout can cover over 24 dues.
    if len(dues) > 24:
        messages.error(
            request,
            "You can pay a maximum of 24 months in advance (2 years)."
        )
        return redirect("payments:my_payments")

    # Prevent duplicate checkouts, but first reconcile any existing pending
    # checkout with PayMongo. Leaving the checkout page does not send a reliable
    # cancellation signal to Django, so do not infer cancellation from the browser.
    pending_transactions = (
        PayMongoTransaction.objects.filter(
            member=request.user,
            status=PayMongoTransactionStatus.PENDING,
        )
        .filter(
            models.Q(due__in=dues) | models.Q(covered_dues__in=dues)
        )
        .distinct()
    )

    for pending_transaction in pending_transactions:
        if not pending_transaction.checkout_session_id:
            messages.error(
                request,
                "An earlier PayMongo checkout is still pending and cannot be verified. "
                "Please contact the administrator before retrying."
            )
            return redirect("payments:my_payments")

        try:
            verify_response = requests.get(
                f"https://api.paymongo.com/v1/checkout_sessions/{pending_transaction.checkout_session_id}",
                auth=(settings.PAYMONGO_SECRET_KEY, ""),
                timeout=15,
            )
            verify_data = verify_response.json() if verify_response.content else {}
        except (requests.RequestException, ValueError):
            messages.error(
                request,
                "We couldn't verify your previous PayMongo checkout. Please try again shortly."
            )
            return redirect("payments:my_payments")

        if verify_response.status_code >= 400:
            messages.error(
                request,
                "We couldn't verify your previous PayMongo checkout. Please try again later."
            )
            return redirect("payments:my_payments")

        session_attributes = verify_data.get("data", {}).get("attributes", {})
        session_status = str(session_attributes.get("status", "")).strip().lower()

        # Reuse the previous checkout only when it covers exactly the same dues.
        # A browser back action alone does not cancel a PayMongo session.
        if session_status in {"expired", "cancelled", "canceled"}:
            pending_transaction.status = PayMongoTransactionStatus.CANCELLED
            pending_transaction.save(update_fields=["status"])
            continue

        previous_due_ids = set(
            pending_transaction.covered_dues.values_list('id', flat=True)
        )
        if not previous_due_ids:
            previous_due_ids = {pending_transaction.due_id}

        if session_status == "active" and previous_due_ids == selected_ids:
            if pending_transaction.checkout_url:
                return redirect(pending_transaction.checkout_url)

        messages.error(
            request,
            "A previous PayMongo checkout for one or more selected dues is still active, "
            "or its status could not be safely reused. Please use the Continue Payment "
            "button for that checkout before starting a different selection."
        )
        return redirect("payments:my_payments")

    total = sum((due.amount for due in dues), Decimal("0.00"))

    line_items = [
        {
            "currency": "PHP",
            "amount": int(due.amount * 100),
            "name": (
                due.description[:100]
                if due.description
                else f"Monthly Dues - {due.due_date:%B %Y}"
            ),
            "quantity": 1,
        }
        for due in dues
    ]

    payload = {
        "data": {
            "attributes": {
                "line_items": line_items,
                "payment_method_types": [
                    "card",
                    "gcash",
                    "grab_pay",
                    "paymaya",
                ],
                "description": f"Advance payment for {len(dues)} monthly dues",
                "success_url": (
                    "https://www.delnaciavillage.com/payments/payment/success/"
                ),
                "cancel_url": (
                    "https://www.delnaciavillage.com/payments/payment/cancel/"
                ),
                "metadata": {
                    "due_id": str(dues[0].id),
                    "member_id": str(request.user.id),
                    "payment_mode": "advance_monthly_dues",
                },
            }
        }
    }

    try:
        response = requests.post(
            "https://api.paymongo.com/v1/checkout_sessions",
            auth=(settings.PAYMONGO_SECRET_KEY, ""),
            json=payload,
            timeout=30,
        )
        response_data = response.json()

    except (requests.RequestException, ValueError):
        messages.error(
            request,
            "Unable to create the PayMongo checkout. Please try again."
        )
        return redirect("payments:my_payments")

    if response.status_code >= 400:
        error_message = (
            response_data.get("errors", [{}])[0].get(
                "detail",
                "PayMongo could not create the checkout."
            )
        )
        messages.error(request, error_message)
        return redirect("payments:my_payments")

    checkout_data = response_data.get("data", {})
    checkout_id = checkout_data.get("id")
    checkout_url = checkout_data.get("attributes", {}).get("checkout_url")

    if not checkout_id or not checkout_url:
        messages.error(request, "PayMongo did not return a checkout URL.")
        return redirect("payments:my_payments")

    transaction = PayMongoTransaction.objects.create(
        due=dues[0],
        member=request.user,
        checkout_session_id=checkout_id,
        amount=total,
        status=PayMongoTransactionStatus.PENDING,
        checkout_url=checkout_url,
    )
    transaction.covered_dues.set(dues)

    return redirect(checkout_url)

@login_required
def paymongo_success(request):
    """
    PayMongo redirects the member here after checkout.

    IMPORTANT:
    This does NOT mark the payment as paid.
    The webhook will confirm the payment later.
    """

    messages.info(
        request,
        "Payment checkout completed. Your payment is being confirmed."
    )

    return redirect('payments:my_payments')


@login_required
def paymongo_cancel(request):
    """
    Member cancelled the PayMongo checkout.
    """

    messages.warning(
        request,
        "Payment was cancelled."
    )

    return redirect('payments:my_payments')

@csrf_exempt
@transaction.atomic
def paymongo_webhook(request):
    if request.method != "POST":
        return JsonResponse(
            {"detail": "Method not allowed"},
            status=405
        )

    # =========================================================
    # GET PAYMONGO SIGNATURE
    # =========================================================

    signature = request.headers.get(
        "Paymongo-Signature",
        ""
    )

    webhook_secret = settings.PAYMONGO_WEBHOOK_SECRET

    if not webhook_secret:
        return JsonResponse(
            {"detail": "Webhook secret is not configured"},
            status=500
        )

    payload = request.body

    # =========================================================
    # VERIFY PAYMONGO WEBHOOK SIGNATURE
    # =========================================================

    try:
        signature_parts = {}

        for part in signature.split(","):
            if "=" in part:
                key, value = part.split("=", 1)
                signature_parts[key] = value

        timestamp = signature_parts.get("t")
        test_signature = signature_parts.get("te")

        if not timestamp:
            return JsonResponse(
                {"detail": "Invalid webhook signature"},
                status=400
            )

        # TEST MODE
        received_signature = test_signature

        if not received_signature:
            return JsonResponse(
                {"detail": "Missing webhook signature"},
                status=400
            )

        signed_payload = (
            f"{timestamp}.{payload.decode('utf-8')}"
        )

        expected_signature = hmac.new(
            webhook_secret.encode("utf-8"),
            signed_payload.encode("utf-8"),
            hashlib.sha256
        ).hexdigest()

        if not hmac.compare_digest(
            expected_signature,
            received_signature
        ):
            return JsonResponse(
                {"detail": "Invalid webhook signature"},
                status=400
            )

    except Exception:
        return JsonResponse(
            {"detail": "Unable to verify webhook"},
            status=400
        )

    # =========================================================
    # READ WEBHOOK DATA
    # =========================================================

    try:
        data = json.loads(payload)
    except (ValueError, json.JSONDecodeError):
        return JsonResponse(
            {"detail": "Invalid JSON"},
            status=400
        )

    event_data = data.get("data", {})
    event_id = event_data.get("id")

    attributes = event_data.get(
        "attributes",
        {}
    )

    event_type = attributes.get("type")

    print(
        "PAYMONGO WEBHOOK EVENT:",
        event_type
    )

    # =========================================================
    # REFUND EVENTS ONLY
    # =========================================================

    if event_type in [
        "payment.refunded",
        "payment.refund.updated",
        "refund.succeeded",
    ]:

        refund_data = attributes.get(
            "data",
            {}
        )

        refund_id = refund_data.get("id")

        refund_attributes = refund_data.get(
            "attributes",
            {}
        )

        refund_status = refund_attributes.get("status")
        payment_id = refund_attributes.get("payment_id")

        print(
            "PAYMONGO REFUND EVENT:",
            event_type,
            refund_id,
            payment_id,
            refund_status
        )

        # Only continue when the refund actually succeeded.
        if event_type == "payment.refund.updated":
            if refund_status != "succeeded":
                return JsonResponse(
                    {"received": True},
                    status=200
                )

        if event_type in [
            "payment.refunded",
            "refund.succeeded",
        ]:
            if refund_status and refund_status != "succeeded":
                return JsonResponse(
                    {"received": True},
                    status=200
                )

        if not refund_id:
            return JsonResponse(
                {"received": True},
                status=200
            )

        # -----------------------------------------------------
        # Other HOA fee refund: the refund ID directly identifies
        # the refund record, so it can be reconciled before the
        # legacy asset/booking transaction matching logic.
        # -----------------------------------------------------
        additional_fee_refund = (
            AdditionalFeeRefund.objects
            .filter(paymongo_refund_id=refund_id)
            .select_related("due", "payment", "due__member")
            .first()
        )
        if additional_fee_refund:
            if additional_fee_refund.status != AdditionalFeeRefund.Status.REFUNDED:
                additional_fee_refund.status = AdditionalFeeRefund.Status.REFUNDED
                additional_fee_refund.refunded_at = timezone.now()
                additional_fee_refund.reference = refund_id
                additional_fee_refund.remarks = (
                    f"PayMongo refund successfully confirmed. Refund ID: {refund_id}."
                )
                additional_fee_refund.save(update_fields=[
                    "status", "refunded_at", "reference", "remarks"
                ])
                fee_due = additional_fee_refund.due
                fee_member = fee_due.member
                fee_label = fee_due.get_fee_name_display() or fee_due.description or "Other HOA Fee"
                notify_user(
                    fee_member,
                    "Other HOA Fee refunded",
                    f"Your refundable HOA fee '{fee_label}' of PHP {additional_fee_refund.amount:,.2f} was successfully refunded through PayMongo.",
                    "/payments/",
                )
                notify_admins(
                    "Other HOA Fee refund confirmed",
                    f"{fee_member.get_full_name() or fee_member.username}'s refund of PHP {additional_fee_refund.amount:,.2f} was confirmed by PayMongo.",
                    "/payments/admin/submissions/",
                )
                Activity.objects.create(
                    user=fee_member,
                    activity_type="REFUND",
                    title="Other HOA Fee Refunded",
                    description=f"Your Other HOA Fee '{fee_label}' of PHP {additional_fee_refund.amount:,.2f} was successfully refunded through PayMongo.",
                    status="Refunded",
                )
            return JsonResponse({"received": True}, status=200)

        # -----------------------------------------------------
        # Find original PayMongo transaction
        # -----------------------------------------------------

        paymongo_transaction = None

        if payment_id:
            paymongo_transaction = (
                PayMongoTransaction.objects
                .filter(
                    payment_id=payment_id
                )
                .select_related(
                    "due",
                    "member",
                )
                .first()
            )

        if not paymongo_transaction:
            print(
                "PAYMONGO REFUND: Original transaction not found",
                payment_id
            )

            return JsonResponse(
                {"received": True},
                status=200
            )

        due = paymongo_transaction.due

        # =====================================================
        # ASSET SECURITY DEPOSIT REFUND
        # =====================================================

        asset_borrow_request = None

        borrow_match = re.search(
            r"Borrow Request #(\d+)$",
            due.description or ""
        )

        if borrow_match:
            borrow_request_id = borrow_match.group(1)

            asset_borrow_request = (
                BorrowRequest.objects
                .filter(
                    id=borrow_request_id,
                    member=paymongo_transaction.member,
                    fee_type="SECURITY_DEPOSIT",
                    fee_amount=paymongo_transaction.amount,
                    status="RETURNED",
                    fee_status__in=[
                        FeeStatus.PAID,
                        FeeStatus.RETURNED,
                        FeeStatus.REFUNDED,
                    ],
                )
                .select_related(
                    "member",
                    "asset",
                )
                .first()
            )
            
        if asset_borrow_request:

            # Update the existing Activity if the refund has already
            # been recorded as returned/refunded.
            if (
                asset_borrow_request.fee_status
                in [
                    FeeStatus.RETURNED,
                    FeeStatus.REFUNDED,
                ]
                and asset_borrow_request.deposit_returned_at
            ):
                refund_activity = (
                    Activity.objects
                    .filter(
                        user=asset_borrow_request.member,
                        activity_type='REFUND',
                        title='Security Deposit Refund Initiated',
                        description__icontains=asset_borrow_request.asset.name,
                    )
                    .order_by('-created_at')
                    .first()
                )

                if refund_activity:
                    refund_activity.title = 'Security Deposit Refunded'
                    refund_activity.description = (
                        f'Your security deposit of PHP '
                        f'{asset_borrow_request.fee_amount} for '
                        f'{asset_borrow_request.asset.name} '
                        f'was successfully refunded through PayMongo.'
                    )
                    refund_activity.status = 'Refunded'
                    refund_activity.save(
                        update_fields=[
                            'title',
                            'description',
                            'status',
                        ]
                    )

                return JsonResponse(
                    {"received": True},
                    status=200
                )
                
            asset_borrow_request.deposit_return_reference = refund_id
            asset_borrow_request.deposit_return_method = "PayMongo"
            asset_borrow_request.deposit_returned_at = timezone.now()
            asset_borrow_request.fee_status = FeeStatus.RETURNED
            asset_borrow_request.deposit_return_remarks = (
                f"PayMongo refund successful. Refund ID: {refund_id}."
            )

            asset_borrow_request.save(
                update_fields=[
                    "deposit_return_reference",
                    "deposit_return_method",
                    "deposit_returned_at",
                    "fee_status",
                    "deposit_return_remarks",
                ]
            )
            
            refund_activity = (
                Activity.objects
                .filter(
                    user=asset_borrow_request.member,
                    activity_type='REFUND',
                    title='Security Deposit Refund Initiated',
                    description__icontains=asset_borrow_request.asset.name,
                )
                .order_by('-created_at')
                .first()
            )

            if refund_activity:
                refund_activity.title = 'Security Deposit Refunded'
                refund_activity.description = (
                    f'Your security deposit of PHP '
                    f'{asset_borrow_request.fee_amount} for '
                    f'{asset_borrow_request.asset.name} '
                    f'was successfully refunded through PayMongo.'
                )
                refund_activity.status = 'Refunded'
                refund_activity.save(
                    update_fields=[
                        'title',
                        'description',
                        'status',
                    ]
                )
            else:
                Activity.objects.create(
                    user=asset_borrow_request.member,
                    activity_type='REFUND',
                    title='Security Deposit Refunded',
                    description=(
                        f'Your security deposit of PHP '
                        f'{asset_borrow_request.fee_amount} for '
                        f'{asset_borrow_request.asset.name} '
                        f'was successfully refunded through PayMongo.'
                    ),
                    status='Refunded',
                )

            notify_user(
                asset_borrow_request.member,
                "Security deposit returned",
                (
                    f"Your security deposit for "
                    f"{asset_borrow_request.asset.name} "
                    f"has been successfully refunded through PayMongo."
                ),
                "/assets/my-requests/",
            )

            notify_admins(
                "Asset security deposit refunded",
                (
                    f"{asset_borrow_request.member.get_full_name() or asset_borrow_request.member.username}'s "
                    f"security deposit for "
                    f"{asset_borrow_request.asset.name} "
                    f"was successfully refunded through PayMongo."
                ),
                "/assets/admin/borrow-requests/",
            )

            return JsonResponse(
                {"received": True},
                status=200
            )

        # =====================================================
        # BOOKING DEPOSIT REFUND
        # =====================================================

        candidate_bookings = (
        Booking.objects
        .filter(
            member=paymongo_transaction.member,
            status__in=[
                BookingStatus.APPROVED,
                BookingStatus.CANCELLED,
            ],
            deposit_return_reference__isnull=False,
        )
        .select_related(
            "member",
            "amenity",
        )
        .order_by("-id")
    )
           

        booking = None

        for candidate in candidate_bookings:

            expected_description = (
                f"Facility booking: "
                f"{candidate.amenity.name} "
                f"on "
                f"{candidate.booking_date} "
                f"({candidate.time_range_display()})"
            )

            if due.description != expected_description:
                continue

            booking = candidate
            break
            expected_description = (
                f"Facility booking: "
                f"{candidate.amenity.name} "
                f"on "
                f"{candidate.booking_date} "
                f"({candidate.time_range_display()})"
            )

            if due.description != expected_description:
                continue

            booking = candidate
            break


        if not booking:
            print(
                "PAYMONGO REFUND: No matching booking found for",
                payment_id,
                due.description,
                paymongo_transaction.amount,
            )

            return JsonResponse(
                {"received": True},
                status=200
            )

        was_already_returned = (
            booking.deposit_status == "RETURNED"
            and booking.deposit_returned_at is not None
        )
        # =====================================================
        # UPDATE BOOKING AFTER SUCCESSFUL PAYMONGO REFUND
        # =====================================================

        booking.deposit_return_reference = refund_id
        booking.deposit_return_method = "PayMongo"
        booking.deposit_returned_at = timezone.now()
        booking.deposit_refunded_amount = (
            Decimal(str(refund_attributes.get("amount", 0)))
            / Decimal("100")
        ).quantize(Decimal("0.01"))
        booking.deposit_status = "RETURNED"
        booking.deposit_return_remarks = (
            f"PayMongo refund successful. Refund ID: {refund_id}."
        )

        booking.save(
            update_fields=[
                "deposit_return_reference",
                "deposit_return_method",
                "deposit_returned_at",
                "deposit_status",
                "deposit_return_remarks",
                "deposit_refunded_amount",

            ]
        )
        
        # Notify member and admins only once per completed refund.
        if not was_already_returned:
            refund_amount = booking.deposit_refunded_amount or Decimal("0.00")

            notify_user(
                booking.member,
                "Booking deposit refunded",
                (
                    f"Your security deposit of PHP "
                    f"{refund_amount:,.2f} for "
                    f"{booking.amenity.name} on "
                    f"{booking.booking_date} has been "
                    f"successfully refunded through PayMongo."
                ),
                "/bookings/my-bookings/",
            )

            notify_admins(
                "Booking deposit refunded",
                (
                    f"{booking.member.get_full_name() or booking.member.username}'s "
                    f"security deposit of PHP {refund_amount:,.2f} "
                    f"for {booking.amenity.name} on "
                    f"{booking.booking_date} was successfully "
                    f"refunded through PayMongo."
                ),
                "/bookings/admin/requests/?category=facility&status=APPROVED",
            )



        return JsonResponse(
            {"received": True},
            status=200
        )
    # =========================================================
    # ONLY PROCESS SUCCESSFUL CHECKOUT PAYMENTS
    # =========================================================

    if event_type not in (
        "checkout_session.payment.paid",
        "payment.paid",
    ):
        return JsonResponse(
            {"received": True},
            status=200
        )

    # PayMongo's payment.paid event contains a Payment resource,
    # while checkout_session.payment.paid contains the Checkout Session.
    # We only have a reliable local mapping for Checkout Session IDs, so
    # payment.paid is handled by reconciling against an existing pending
    # transaction using the member billing email and exact amount.

    # =========================================================
    # GET PAYMONGO PAYMENT / CHECKOUT INFORMATION
    # =========================================================

    resource_data = attributes.get("data", {})
    resource_id = resource_data.get("id")
    resource_attributes = resource_data.get("attributes", {})

    checkout_id = None
    payment_id = None
    due_id = None
    transaction = None
    paid_resource_attributes = resource_attributes

    if event_type == "checkout_session.payment.paid":
        checkout_id = resource_id

        payments = resource_attributes.get("payments", [])
        payment_id = payments[0].get("id") if payments else None

        paid_resource_attributes = (
            payments[0].get("attributes", {})
            if payments
            else {}
        )

        metadata = resource_attributes.get("metadata", {})
        due_id = metadata.get("due_id")

        if not due_id:
            return JsonResponse(
                {"detail": "Due ID not found"},
                status=400
            )

        transaction = (
            PayMongoTransaction.objects
            .select_for_update()
            .filter(checkout_session_id=checkout_id)
            .first()
        )

    else:
        # payment.paid is a Payment resource event. It does not contain
        # the Checkout Session ID, so reconcile it with a pending local
        # transaction using the payment amount and billing email.
        payment_id = resource_id
        payment_amount = resource_attributes.get("amount")
        payment_email = (
            (resource_attributes.get("billing") or {}).get("email")
        )

        amount = None
        try:
            if payment_amount is not None:
                amount = Decimal(str(payment_amount)) / Decimal("100")
        except (InvalidOperation, ValueError):
            amount = None

        
        # Match payment.paid to an existing local transaction.
        transaction = None

        if payment_id:
            transaction = (
                PayMongoTransaction.objects
                .select_for_update()
                .filter(payment_id=payment_id)
                .select_related("member", "due")
                .first()
            )

        # Fallback: match only one pending transaction by exact amount
        # and billing email. Never guess when multiple transactions match.
        if transaction is None and amount is not None and payment_email:
            pending_matches = list(
                PayMongoTransaction.objects
                .select_for_update()
                .filter(
                    status=PayMongoTransactionStatus.PENDING,
                    amount=amount,
                    member__email__iexact=payment_email,
                )
                .select_related("member", "due")
                .order_by("-date_created")[:2]
            )

            if len(pending_matches) == 1:
                transaction = pending_matches[0]

        if transaction:
            checkout_id = transaction.checkout_session_id
            due_id = str(transaction.due_id)

        print(
            "PAYMONGO PAYMENT EVENT:",
            event_type,
            payment_id,
            "matched_transaction=",
            transaction.id if transaction else None,
            "transaction_status=",
            transaction.status if transaction else None,
        )

    if not transaction:
        print(
            "PAYMONGO PAYMENT: Transaction not found",
            checkout_id or payment_id,
        )
        return JsonResponse(
            {"received": True, "matched": False},
            status=200,
        )

        # Acknowledge the webhook so PayMongo does not repeatedly retry an
        # event that we cannot safely associate with a local transaction.
        return JsonResponse(
            {"received": True, "matched": False},
            status=200
        )
        
    # Prevent duplicate processing while repairing payment records
    # if the transaction was marked PAID before processing completed.
    if transaction.status == PayMongoTransactionStatus.PAID:
        if not transaction.payment_id and payment_id:
            transaction.payment_id = payment_id
            transaction.save(update_fields=["payment_id"])

        covered_dues = list(transaction.covered_dues.all())

        if not covered_dues:
            covered_dues = [transaction.due]

        is_advance_payment = bool(transaction.covered_dues.exists())
        checkout_reference = (
            transaction.reference_number or checkout_id or ""
        )[:100]

        for covered_due in covered_dues:
            Payment.objects.get_or_create(
                due=covered_due,
                member=transaction.member,
                reference_number=checkout_reference,
                defaults={
                    "amount_paid": (
                        covered_due.amount
                        if is_advance_payment
                        else transaction.amount
                    ),
                    "status": PaymentStatus.VERIFIED,
                    "date_reviewed": timezone.now(),
                },
            )

            if not covered_due.is_paid:
                covered_due.is_paid = True
                covered_due.save(update_fields=["is_paid"])

        return JsonResponse({"received": True}, status=200)

    # =========================================================
    # VALIDATE PAYMENT AMOUNT AND CURRENCY
    # =========================================================
    paid_amount = paid_resource_attributes.get("amount")
    paid_currency = paid_resource_attributes.get("currency")
    try:
        paid_amount_php = (
            Decimal(str(paid_amount)) / Decimal("100")
            if paid_amount is not None
            else None
        )
    except (InvalidOperation, ValueError):
        paid_amount_php = None

    if (
        paid_amount_php is None
        or paid_currency is None
        or paid_currency.upper() != "PHP"
        or paid_amount_php != transaction.amount
    ):
        print(
            "PAYMONGO PAYMENT VALIDATION FAILED:",
            "transaction_id=", transaction.id,
            "expected_amount=", transaction.amount,
            "received_amount=", paid_amount_php,
            "currency=", paid_currency,
        )

        return JsonResponse(
            {"detail": "Payment amount or currency mismatch"},
            status=400
        )
    # =========================================================
    # MARK PAYMONGO TRANSACTION AS PAID
    # =========================================================

    transaction.status = PayMongoTransactionStatus.PAID
    transaction.event_id = event_id
    transaction.reference_number = checkout_id
    transaction.payment_id = payment_id
    transaction.date_paid = timezone.now()

    transaction.save()
    
   
    print(
        "PAYMONGO PAYMENT SAVED:",
        transaction.id,
        transaction.status,
        transaction.payment_id
    )
    

    
    # Get all dues covered by this checkout.
    # Legacy single-due checkouts will continue to work.
    covered_dues = list(transaction.covered_dues.all())

    if not covered_dues:
        covered_dues = [transaction.due]

    is_advance_payment = bool(transaction.covered_dues.exists())

    # Create one verified payment record per due.
    # Use the individual due amount, not the combined checkout total.
    for covered_due in covered_dues:
        existing_payment = Payment.objects.filter(
            due=covered_due,
            member=transaction.member,
            reference_number=checkout_id[:100],
        ).first()

        if not existing_payment:
            Payment.objects.create(
                due=covered_due,
                member=transaction.member,
                amount_paid=(
                    covered_due.amount
                    if is_advance_payment
                    else transaction.amount
                ),
                reference_number=checkout_id[:100],
                status=PaymentStatus.VERIFIED,
                date_reviewed=timezone.now(),
            )

        if not covered_due.is_paid:
            covered_due.is_paid = True
            covered_due.save(update_fields=["is_paid"])

    # Notify the member about the successful checkout.
    if is_advance_payment:
        paid_months = len(covered_dues)
        payment_description = (
            f"your advance payment covering {paid_months} monthly dues"
        )
    else:
        payment_description = (
            f"{transaction.due.get_due_type_display()}"
        )

    Activity.objects.create(
        user=transaction.member,
        activity_type="PAYMENT",
        title="Payment Successful",
        description=(
            f"Your payment of PHP {transaction.amount} "
            f"for {payment_description} "
            f"was successfully received through PayMongo."
        ),
        status="Paid",
    )

    print(
        "PAYMONGO PAYMENT SAVED:",
        transaction.id,
        transaction.status,
        transaction.payment_id,
    )

        # ============================================================
    # MARK BORROW REQUEST FEE AS PAID
    # ============================================================

    borrow_match = re.search(
        r"Borrow Request #(\d+)$",
        transaction.due.description or ""
    )

    if borrow_match:
        borrow_request_id = int(borrow_match.group(1))

        borrow_request = (
            BorrowRequest.objects
            .select_for_update()
            .filter(
                id=borrow_request_id,
                member=transaction.member,
            )
            .first()
        )

        if borrow_request:
            if borrow_request.fee_status == FeeStatus.PENDING:
                borrow_request.fee_status = FeeStatus.PAID
                borrow_request.save(
                    update_fields=["fee_status"]
                )

            print(
                "BORROW PAYMENT MATCHED:",
                "borrow_request_id=", borrow_request.id,
                "fee_status=", borrow_request.fee_status,
                "transaction_id=", transaction.id,
            )
        else:
            print(
                "BORROW REQUEST NOT FOUND:",
                "borrow_request_id=", borrow_request_id,
                "member_id=", transaction.member_id,
                "due_id=", transaction.due_id,
            )
    else:
        print(
            "BORROW REQUEST ID NOT FOUND IN DUE DESCRIPTION:",
            transaction.due.description,
        )    
# =========================================================
# MARK BOOKING SECURITY DEPOSIT AS PENDING
# =========================================================

    booking_match = re.search(
        r'^Facility booking: (.+?) on (\d{4}-\d{2}-\d{2}) \((.+?)\)$',
        transaction.due.description or ''
    )

    if booking_match:
        amenity_name = booking_match.group(1)
        booking_date = booking_match.group(2)
        booking_time = booking_match.group(3)

        
        booking = (
            Booking.objects
            .filter(
                member=transaction.member,
                amenity__name=amenity_name,
                booking_date=booking_date,
                deposit_status='NOT_REQUIRED',
            )
            .order_by('-id')
            .first()
        )


        print(
            "BOOKING PAYMENT MATCH:",
            {
                "member": transaction.member.id,
                "amenity": amenity_name,
                "booking_date": booking_date,
                "amount": transaction.amount,
                "booking_found": bool(booking),
                "expected_time": booking_time,
                "actual_time": (
                    booking.time_range_display()
                    if booking
                    else None
                ),
            }
        )

        if booking and booking.time_range_display() == booking_time:
            booking.deposit_status = 'PENDING'

            booking.save(
                update_fields=['deposit_status']
            )

            print(
                "BOOKING DEPOSIT STATUS UPDATED:",
                booking.id,
                booking.deposit_status
            )
        else:
            print(
                "BOOKING DEPOSIT STATUS NOT UPDATED"
            )
    # =========================================================
    # UPDATE MEMBER GOOD STANDING
    # =========================================================

    update_member_good_standing(
        transaction.due.member
    )

    # =========================================================
    # NOTIFY MEMBER
    # =========================================================

    notify_user(
        transaction.member,
        "Payment successful",
        (
            f"Your payment of ₱{transaction.amount:,.2f} for "
            f"{payment_description} has been successfully received "
            f"through PayMongo."
        ),
        "/payments/",
    )
    
    # Notify admins about successful PayMongo payment.
    if is_advance_payment:
        admin_payment_message = (
            f"{transaction.member.get_full_name() or transaction.member.username} "
            f"successfully paid ₱{transaction.amount:,.2f} via PayMongo "
            f"for an advance payment covering {len(covered_dues)} monthly dues."
        )
    else:
        admin_payment_message = (
            f"{transaction.member.get_full_name() or transaction.member.username} "
            f"successfully paid ₱{transaction.amount:,.2f} via PayMongo."
        )

    notify_admins(
        "Payment received",
        admin_payment_message,
        "/payments/admin/submissions/",
    )

    return JsonResponse(
        {"received": True},
        status=200
    )
    
@login_required
def monthly_dues_reminder(request):
    user = request.user
    today = timezone.localdate()

    # Create any missing monthly dues before listing them, so the page works
    # even when the member has not visited My Payments or the dashboard first.
    auto_generate_monthly_dues()
    generate_future_monthly_dues_for_member(user, months=24)
    generate_future_tenant_monthly_dues(user, months=24)

    monthly_dues = list(
        Due.objects
        .filter(
            member=user,
            due_type=DueType.MONTHLY,
            is_archived=False,
        )
        .order_by('due_date', 'id')
    )

    # For each unpaid month, prepare the IDs of every earlier unpaid monthly
    # due through that month. The Pay Now form submits these IDs to the
    # existing server-side validated PayMongo advance checkout.
    eligible_unpaid_monthly_dues = list(
        Due.objects.filter(
            member=user,
            due_type=DueType.MONTHLY,
            is_paid=False,
            is_archived=False,
        ).order_by('due_date', 'id')
    )

    for due in monthly_dues:
        if due.is_paid:
            due.reminder_status = 'Paid'
            due.reminder_class = 'success'
            due.checkout_due_ids = []
        else:
            due.checkout_due_ids = [
                earlier_due.id
                for earlier_due in eligible_unpaid_monthly_dues
                if (earlier_due.due_date, earlier_due.id) <= (due.due_date, due.id)
            ]

            if due.due_date < today:
                days_overdue = (today - due.due_date).days
                due.reminder_status = (
                    f'Overdue — {days_overdue} '
                    f'{"day" if days_overdue == 1 else "days"} overdue'
                )
                due.reminder_class = 'danger'
            elif due.due_date == today:
                due.reminder_status = 'Due Today'
                due.reminder_class = 'danger'
            else:
                days_left = (due.due_date - today).days
                if days_left == 1:
                    due.reminder_status = 'Due Tomorrow'
                else:
                    due.reminder_status = f'Due Soon — {days_left} days left'
                due.reminder_class = 'warning'

    return render(request, 'payments/monthly_dues.html', {
        'monthly_dues': monthly_dues,
        'today': today,
    })
# ============================================================
# ADMIN VIEWS
# ============================================================

# --- SECTION: Admin — All Dues ---
# Purpose: Admin sees all dues across all members with filter options.

@admin_required
def admin_dues_list(request):

    """Admin views all dues with filter options and refund information."""

    auto_generate_monthly_dues()
    
    # Restore missing dues for previously approved asset borrow requests.
    # get_or_create prevents duplicate dues for the same request description.
    approved_borrow_requests = (
        BorrowRequest.objects
        .filter(
            status=BorrowStatus.APPROVED,
            fee_status=FeeStatus.PENDING,
            fee_amount__gt=0,
        )
        .select_related('member', 'asset')
    )

    for borrow_request in approved_borrow_requests:
        description = (
            f"Asset borrowing payment - "
            f"{borrow_request.asset.name} - "
            f"Borrow Request #{borrow_request.id}"
        )

        Due.objects.get_or_create(
            member=borrow_request.member,
            due_type=DueType.BORROW,
            description=description,
            defaults={
                'amount': borrow_request.fee_amount,
                'due_date': borrow_request.borrow_date,
                'is_paid': False,
            },
        )

    member_filter = request.GET.get('member', '')
    status_filter = request.GET.get('status', '')
    type_filter = request.GET.get('type', '')

    show_archived = request.GET.get('view') == 'archived'

    dues_qs = (
        Due.objects
        .filter(is_archived=show_archived)
        .select_related('member')
        .order_by('-date_created')
    )

    if type_filter:
        dues_qs = dues_qs.filter(due_type=type_filter)
    refresh_good_standing_for_all_members()

    if member_filter:
        dues_qs = dues_qs.filter(member__id=member_filter)

    today = timezone.localdate()

    if status_filter == 'paid':
        dues_qs = dues_qs.filter(is_paid=True)

    elif status_filter == 'unpaid':
        dues_qs = dues_qs.filter(is_paid=False)

    elif status_filter == 'overdue':
        dues_qs = dues_qs.filter(
            is_paid=False,
            due_date__lt=today,
        )
    paginator = Paginator(dues_qs, 10)
    page_obj = paginator.get_page(request.GET.get('page'))

    refund_info = {}

    for due in page_obj.object_list:
        # Refund details for Other HOA fees, asset deposits, and facility deposits.
        info = get_refund_info(due, due.member)
        due.refund_info = info
        if info is not None:
            refund_info[due.id] = info

        # Refund button for refundable Other HOA fees (used by admin_dues_list.html).
        due.refund_payment = None
        if (
            not show_archived
            and due.is_additional_fee
            and due.is_refundable
            and due.is_paid
            and not AdditionalFeeRefund.objects.filter(
                due=due,
                status__in=[
                    AdditionalFeeRefund.Status.PENDING,
                    AdditionalFeeRefund.Status.REFUNDED,
                ],
            ).exists()
        ):
            due.refund_payment = (
                due.payments
                .filter(status=PaymentStatus.VERIFIED)
                .order_by('-id')
                .first()
            )

    members = CustomUser.objects.filter(
        is_approved=True,
        is_active=True
    ).order_by('last_name')

    return render(request, 'payments/admin_dues_list.html', {
        'dues': page_obj,
        'page_obj': page_obj,
        'members': members,
        'member_filter': member_filter,
        'status_filter': status_filter,
        'type_filter': type_filter,
        'refund_info': refund_info,
        'show_archived': show_archived,
    })



@admin_required
def admin_cash_payment(request, due_id):
    """Admin records a cash payment and updates linked Borrow Request fees."""

    if request.method != 'POST':
        return redirect('payments:admin_dues_list')

    with transaction.atomic():
        due = get_object_or_404(
            Due.objects.select_for_update(),
            id=due_id,
            is_archived=False,
        )

        if due.is_paid:
            messages.warning(
                request,
                "This due is already paid. No additional payment was recorded."
            )
            return redirect('payments:admin_dues_list')

        now = timezone.now()
        cash_reference = (
            f"CASH-DUE-{due.id}-{now.strftime('%Y%m%d%H%M%S%f')}"
        )

        Payment.objects.create(
            due=due,
            member=due.member,
            amount_paid=due.amount,
            payment_method='CASH',
            reference_number=cash_reference,
            status=PaymentStatus.VERIFIED,
            date_reviewed=now,
        )

        due.is_paid = True
        due.save(update_fields=['is_paid'])

                # Sync the linked asset Borrow Request fee status.
        if due.due_type == DueType.BORROW:
            match = re.search(
                r"Borrow Request #(\d+)",
                due.description or "",
            )

            if match:
                borrow_request = BorrowRequest.objects.filter(
                    id=match.group(1),
                    member=due.member,
                ).first()

                if (
                    borrow_request
                    and borrow_request.fee_status == FeeStatus.PENDING
                ):
                    borrow_request.fee_status = FeeStatus.PAID
                    borrow_request.save(update_fields=["fee_status"])
                    
    update_member_good_standing(due.member)

    notify_user(
        due.member,
        "Cash payment received",
        (
            f"Your cash payment of ₱{due.amount:,.2f} "
            f"for {due.get_due_type_display()} has been recorded."
        ),
        "/payments/",
    )

    messages.success(
        request,
        f"Cash payment of ₱{due.amount:,.2f} recorded successfully."
    )

    return redirect('payments:admin_dues_list')

# --- SECTION: Admin — Create Due ---

@admin_required
def admin_due_create(request):
    """Create a regular monthly/special due or an additional HOA fee using the same form template."""
    is_additional_fee = request.GET.get('type') == 'additional' or request.POST.get('fee_mode') == 'additional'
    FormClass = AdditionalHOAFeeForm if is_additional_fee else DueForm

    if request.method == 'POST':
        form = FormClass(request.POST)
        if form.is_valid():
            created_due = form.save(commit=False)
            if is_additional_fee:
                created_due.due_type = DueType.OTHER
                created_due.is_additional_fee = True
            created_due.save()

            fee_label = created_due.get_fee_name_display() if is_additional_fee else created_due.get_due_type_display()
            title = 'New HOA Fee Posted' if is_additional_fee else 'New Due Posted'
            Activity.objects.create(
                user=created_due.member,
                activity_type='DUES',
                title=title,
                description=(
                    f'{fee_label} of PHP {created_due.amount:,.2f} '
                    f'has been posted to your account.'
                ),
                status='Unpaid',
            )
            update_member_good_standing(created_due.member)
            notify_user(
                created_due.member,
                'New HOA fee posted' if is_additional_fee else 'New due posted',
                (
                    f'{fee_label} of PHP {created_due.amount:,.2f} '
                    f'is due on {created_due.due_date:%b %d, %Y}.'
                ),
                '/payments/',
            )
            messages.success(request, 'Additional HOA fee created successfully.' if is_additional_fee else 'Due created successfully.')
            return redirect('payments:admin_dues_list')
    else:
        form = FormClass()

    return render(request, 'payments/admin_due_form.html', {
        'form': form,
        'is_additional_fee': is_additional_fee,
        'form_title': 'Create Additional HOA Fee' if is_additional_fee else 'Create Monthly/Special Due',
    })


# --- SECTION: Admin — Additional HOA Fees ---

@admin_required
def admin_additional_fees(request):
    """Keep the old URL working, but show the existing unified dues list."""
    return redirect('payments:admin_dues_list')


@admin_required
def admin_additional_fee_create(request):
    """Keep the old URL working while reusing the existing due form."""
    return redirect(f"{reverse('payments:admin_due_create')}?type=additional")


# --- SECTION: Admin — Archive / Restore Due ---

@admin_required
def admin_due_archive(request, due_id):
    """Soft-archive a due without deleting or changing its payment status."""
    if request.method != 'POST':
        return redirect('payments:admin_dues_list')

    due = get_object_or_404(Due, id=due_id, is_archived=False)
    if not due.is_paid:
        messages.warning(request, "Only paid due records can be archived.")
        return redirect('payments:admin_dues_list')

    due.is_archived = True
    due.save(update_fields=['is_archived'])

    messages.success(request, "Paid due record archived. Its payment and refund records were not changed.")
    return redirect('payments:admin_dues_list')


@admin_required
def admin_due_restore(request, due_id):
    """Restore an archived due without changing its payment status."""
    if request.method != 'POST':
        return redirect(f"{reverse('payments:admin_dues_list')}?view=archived")

    due = get_object_or_404(Due, id=due_id, is_archived=True)
    due.is_archived = False
    due.save(update_fields=['is_archived'])

    messages.success(request, "Due record restored to active Dues Management.")
    return redirect(f"{reverse('payments:admin_dues_list')}?view=archived")


# Backward-compatible route alias: old delete URL now archives instead of deleting.
@admin_required
def admin_due_delete(request, due_id):
    return admin_due_archive(request, due_id)


BORROW_DESCRIPTION_RE = re.compile(r"Borrow Request #(\d+)$")
FACILITY_DESCRIPTION_RE = re.compile(
    r"^Facility booking: (.+?) on (\d{4}-\d{2}-\d{2}) \((.+?)\)$"
)


def _refund_eligible_payments(candidates):
    """
    Return the candidate payments that still have a refund to pay out.

    Uses a fixed number of queries (one per deposit type) instead of several
    per payment, so the To Refund tab does not time out as history grows.
    """
    payments_by_id = {p.id: p for p in candidates}
    eligible = {}  # payment.id -> (refund_type, refund_amount)

    fee_candidates = []
    borrow_links = {}   # payment.id -> borrow request id
    booking_links = {}  # payment.id -> (amenity name, booking date, time range)

    for payment in candidates:
        due = payment.due
        if not due:
            continue

        if due.is_additional_fee and due.is_refundable:
            if due.is_paid and payment.status == PaymentStatus.VERIFIED:
                fee_candidates.append(payment)
            continue

        description = (due.description or "").strip()
        if not description:
            continue

        borrow_match = BORROW_DESCRIPTION_RE.search(description)
        if borrow_match:
            borrow_links[payment.id] = int(borrow_match.group(1))
            continue

        booking_match = FACILITY_DESCRIPTION_RE.match(description)
        if booking_match:
            booking_links[payment.id] = booking_match.groups()

    # 1) Other HOA fees: one query for every blocked due.
    if fee_candidates:
        blocked_due_ids = set(
            AdditionalFeeRefund.objects
            .filter(
                due_id__in={p.due_id for p in fee_candidates},
                status__in=[
                    AdditionalFeeRefund.Status.PENDING,
                    AdditionalFeeRefund.Status.REFUNDED,
                ],
            )
            .values_list("due_id", flat=True)
        )
        for payment in fee_candidates:
            if payment.due_id not in blocked_due_ids:
                eligible[payment.id] = (
                    "Other HOA Fee Refund",
                    Decimal(str(payment.due.amount or payment.amount_paid or 0)),
                )

    # 2) Asset security deposits: one query for all linked borrow requests.
    if borrow_links:
        borrow_requests = BorrowRequest.objects.filter(
            id__in=set(borrow_links.values()),
            fee_type="SECURITY_DEPOSIT",
            fee_status=FeeStatus.PAID,
            status="RETURNED",
        )
        borrow_by_key = {(br.id, br.member_id): br for br in borrow_requests}

        for payment_id, borrow_id in borrow_links.items():
            payment = payments_by_id[payment_id]
            borrow_request = borrow_by_key.get((borrow_id, payment.member_id))
            if (
                borrow_request
                and not borrow_request.deposit_return_reference
                and not hasattr(borrow_request, "damage_report")
            ):
                eligible[payment_id] = (
                    "Asset Security Deposit",
                    Decimal(str(borrow_request.fee_amount or 0)),
                )

    # 3) Facility deposits: one query for all related bookings.
    if booking_links:
        bookings = (
            Booking.objects
            .filter(
                member_id__in={payments_by_id[pid].member_id for pid in booking_links},
                amenity__name__in={v[0] for v in booking_links.values()},
                booking_date__in={v[1] for v in booking_links.values()},
                status__in=[BookingStatus.APPROVED, BookingStatus.CANCELLED],
            )
            .select_related("amenity")
            .order_by("-id")
        )
        bookings_by_key = defaultdict(list)
        for booking in bookings:
            key = (booking.member_id, booking.amenity.name, booking.booking_date.isoformat())
            bookings_by_key[key].append(booking)

        for payment_id, (amenity_name, booking_date, booking_time) in booking_links.items():
            payment = payments_by_id[payment_id]
            wanted_time = re.sub(r"\s+", " ", booking_time.strip())
            key = (payment.member_id, amenity_name, booking_date)
            for booking in bookings_by_key.get(key, []):
                if booking.deposit_return_reference:
                    continue
                booking_time_text = re.sub(r"\s+", " ", booking.time_range_display().strip())
                if booking_time_text != wanted_time:
                    continue
                refund_amount = get_booking_refund_target(booking)
                if refund_amount > Decimal("0.00"):
                    eligible[payment_id] = ("Facility Booking Refund", refund_amount)
                    break

    # Keep the original ordering and set the same display fields as before.
    results = []
    for payment in candidates:
        if payment.id not in eligible:
            continue
        refund_type, refund_amount = eligible[payment.id]
        payment.can_refund = True
        payment.refund_type = refund_type
        payment.refund_amount = refund_amount
        payment.refund_record = None
        payment.refund_status_display = None
        payment.refund_method_display = None
        payment.is_cash_refund = str(payment.payment_method or "").strip().upper() == "CASH"
        results.append(payment)
    return results


@admin_required
def admin_payments_list(request):
    """Admin views active/archived payment submissions, including a To Refund filter."""

    status_filter = request.GET.get('status', '')
    show_archived = request.GET.get('view') == 'archived'

    payments_qs = (
        Payment.objects
        .filter(is_archived=show_archived)
        .select_related('member', 'due')
        .order_by('-date_submitted')
    )

    # To Refund is a special filter, not a Payment.status value.
    if status_filter and status_filter != 'TO_REFUND':
        payments_qs = payments_qs.filter(status=status_filter)

    def attach_refund_details(payment):
        payment.can_refund = False
        payment.refund_type = None
        payment.refund_amount = Decimal('0.00')

        # Latest refund details (Other HOA fee, asset deposit, or facility
        # deposit) so the table can show them even after the payment is no
        # longer refundable.
        payment.refund_record = None
        payment.refund_status_display = None
        payment.refund_method_display = None
        info = get_refund_info(payment.due, payment.member, payment)
        if info:
            payment.refund_record = info
            payment.refund_status_display = info["status"]
            payment.refund_method_display = info["method"] or "—"

        # Use one explicit flag for every Cash/PayMongo label in the template.
        payment.is_cash_refund = (
            str(getattr(payment, 'payment_method', '') or '').strip().upper() == 'CASH'
        )

        due = payment.due
        if not due:
            return

        # Admin-created Other HOA fees: show a refund action only when the
        # due is marked refundable and paid, and no refund is pending/completed.
        if due.is_additional_fee and due.is_refundable:
            if not due.is_paid or payment.status != PaymentStatus.VERIFIED:
                return

            existing_refunds = AdditionalFeeRefund.objects.filter(due=due)
            if existing_refunds.filter(
                status__in=[
                    AdditionalFeeRefund.Status.PENDING,
                    AdditionalFeeRefund.Status.REFUNDED,
                ]
            ).exists():
                return

            payment.can_refund = True
            payment.refund_type = "Other HOA Fee Refund"
            payment.refund_amount = Decimal(str(due.amount or payment.amount_paid or 0))
            return

        if not due.description:
            return

        borrow_match = re.search(r"Borrow Request #(\d+)$", due.description or "")
        if borrow_match:
            borrow_request = (
                BorrowRequest.objects
                .filter(
                    id=borrow_match.group(1),
                    member=payment.member,
                    fee_type="SECURITY_DEPOSIT",
                    fee_status=FeeStatus.PAID,
                    status="RETURNED",
                )
                .first()
            )
            if (
                borrow_request
                and not hasattr(borrow_request, 'damage_report')
                and not borrow_request.deposit_return_reference
            ):
                payment.can_refund = True
                payment.refund_type = "Asset Security Deposit"
                payment.refund_amount = Decimal(str(borrow_request.fee_amount or 0))
                return

        booking_match = re.search(
            r"^Facility booking: (.+?) on (\d{4}-\d{2}-\d{2}) \((.+?)\)$",
            due.description or ""
        )
        if booking_match:
            amenity_name, booking_date, booking_time = booking_match.groups()
            bookings = (
                Booking.objects
                .filter(
                    member=payment.member,
                    amenity__name=amenity_name,
                    booking_date=booking_date,
                    status__in=[BookingStatus.APPROVED, BookingStatus.CANCELLED],
                )
                .select_related('amenity')
                .order_by('-id')
            )
            for booking in bookings:
                normalized_booking_time = re.sub(r'\s+', ' ', booking.time_range_display().strip())
                normalized_payment_time = re.sub(r'\s+', ' ', booking_time.strip())
                if (
                    normalized_booking_time == normalized_payment_time
                    and not booking.deposit_return_reference
                ):
                    refund_amount = get_booking_refund_target(booking)
                    if refund_amount > Decimal('0.00'):
                        payment.can_refund = True
                        payment.refund_type = "Facility Booking Refund"
                        payment.refund_amount = refund_amount
                        return

    if status_filter == 'TO_REFUND':
        # Narrow to payments that could possibly be refundable, then let the
        # bulk helper decide eligibility without per-row queries.
        refund_candidates = list(
            payments_qs.filter(
                models.Q(
                    due__is_additional_fee=True,
                    due__is_refundable=True,
                    due__is_paid=True,
                    status=PaymentStatus.VERIFIED,
                )
                | models.Q(due__description__contains='Borrow Request #')
                | models.Q(due__description__startswith='Facility booking:')
            ).distinct()
        )
        paginator = Paginator(_refund_eligible_payments(refund_candidates), 10)
    else:
        paginator = Paginator(payments_qs, 10)

    page_obj = paginator.get_page(request.GET.get('page'))

    # Per-row refund details are only needed for the visible page of regular tabs.
    if status_filter != 'TO_REFUND':
        for payment in page_obj:
            attach_refund_details(payment)

    return render(
        request,
        'payments/admin_payments_list.html',
        {
            'payments': page_obj,
            'page_obj': page_obj,
            'status_choices': [
                (status.value, status.label)
                for status in PaymentStatus
            ],
            'status_filter': status_filter,
            'show_archived': show_archived,
        }
    )


@admin_required
def archive_payment_submissions(request):
    """Bulk-archive eligible submissions, protecting deposits that are still owed."""
    if request.method != 'POST':
        return redirect('payments:admin_payments_list')

    payment_ids = request.POST.getlist('payment_ids')
    if not payment_ids:
        messages.warning(request, "Select at least one payment submission to archive.")
        return redirect('payments:admin_payments_list')

    # Fetch the selected payments in one query. Related member/due data is joined.
    selected_payments = list(
        Payment.objects
        .filter(id__in=payment_ids, is_archived=False)
        .select_related('member', 'due')
    )
    if not selected_payments:
        messages.warning(request, "No eligible payment submissions were selected.")
        return redirect('payments:admin_payments_list')

    # Parse linked deposit descriptions first, then fetch related records in batches
    # rather than issuing one or more queries for every selected payment.
    borrow_ids = set()
    booking_keys = set()
    payment_links = {}

    borrow_pattern = re.compile(r"Borrow Request #(\d+)$")
    booking_pattern = re.compile(
        r"^Facility booking: (.+?) on (\d{4}-\d{2}-\d{2}) \((.+?)\)$"
    )

    for payment in selected_payments:
        description = (payment.due.description or '').strip() if payment.due else ''
        borrow_match = borrow_pattern.search(description)
        if borrow_match:
            borrow_id = int(borrow_match.group(1))
            borrow_ids.add(borrow_id)
            payment_links[payment.id] = ('borrow', borrow_id)
            continue

        booking_match = booking_pattern.match(description)
        if booking_match:
            amenity_name, booking_date, booking_time = booking_match.groups()
            key = (payment.member_id, amenity_name, booking_date, booking_time)
            booking_keys.add(key)
            payment_links[payment.id] = ('booking', key)

    borrow_requests = {
        request_obj.id: request_obj
        for request_obj in BorrowRequest.objects.filter(
            id__in=borrow_ids,
            member_id__in=[p.member_id for p in selected_payments],
            fee_type="SECURITY_DEPOSIT",
        ).only('id', 'member_id', 'fee_status')
    } if borrow_ids else {}

    # Build a single OR query for the distinct booking member/amenity/date pairs.
    booking_q = models.Q()
    for member_id, amenity_name, booking_date, _booking_time in booking_keys:
        booking_q |= models.Q(
            member_id=member_id,
            amenity__name=amenity_name,
            booking_date=booking_date,
            status__in=[BookingStatus.APPROVED, BookingStatus.CANCELLED],
        )

    booking_status_by_key = {}
    if booking_keys:
        related_bookings = (
            Booking.objects.filter(booking_q)
            .select_related('amenity')
            .order_by('-id')
        )
        # Match the same latest booking whose displayed time equals the payment description.
        for booking in related_bookings:
            key = (
                booking.member_id,
                booking.amenity.name,
                booking.booking_date.isoformat(),
                booking.time_range_display(),
            )
            if key in booking_keys and key not in booking_status_by_key:
                booking_status_by_key[key] = str(booking.deposit_status or '').upper()

    completed_borrow_statuses = {FeeStatus.RETURNED, FeeStatus.REFUNDED}
    completed_booking_statuses = {'RETURNED', 'REFUNDED'}
    eligible_ids = []
    blocked_count = 0

    for payment in selected_payments:
        link = payment_links.get(payment.id)
        deposit_still_owed = False

        if link and link[0] == 'borrow':
            borrow_request = borrow_requests.get(link[1])
            # If the description points to a borrow request but that record cannot
            # be found, fail closed: do not archive a payment whose deposit status
            # cannot be verified safely.
            deposit_still_owed = (
                borrow_request is None
                or borrow_request.fee_status not in completed_borrow_statuses
            )
        elif link and link[0] == 'booking':
            deposit_status = booking_status_by_key.get(link[1])
            # Likewise, unknown/missing booking status is not proof of a returned deposit.
            deposit_still_owed = (
                deposit_status is None
                or deposit_status not in completed_booking_statuses
            )

        if deposit_still_owed:
            blocked_count += 1
        else:
            eligible_ids.append(payment.id)

    # One bulk UPDATE preserves payment/refund records and changes only archive flag.
    updated = Payment.objects.filter(
        id__in=eligible_ids,
        is_archived=False,
    ).update(is_archived=True) if eligible_ids else 0

    if blocked_count:
        messages.warning(
            request,
            f"{blocked_count} payment submission(s) were not archived because "
            "their security deposit has not been confirmed as returned/refunded."
        )
    if updated:
        messages.success(request, f"{updated} payment submission(s) archived.")
    elif not blocked_count:
        messages.warning(request, "No eligible payment submissions were selected.")

    return redirect('payments:admin_payments_list')


@admin_required
def restore_payment_submissions(request):
    """Bulk-restore selected archived payment submissions."""
    if request.method != 'POST':
        return redirect(f"{reverse('payments:admin_payments_list')}?view=archived")

    payment_ids = request.POST.getlist('payment_ids')
    if not payment_ids:
        messages.warning(request, "Select at least one archived submission to restore.")
        return redirect(f"{reverse('payments:admin_payments_list')}?view=archived")

    updated = Payment.objects.filter(
        id__in=payment_ids,
        is_archived=True,
    ).update(is_archived=False)

    if updated:
        messages.success(request, f"{updated} payment submission(s) restored.")
    else:
        messages.warning(request, "No eligible archived submissions were selected.")

    return redirect(f"{reverse('payments:admin_payments_list')}?view=archived")


# ============================================================
# ADMIN — REFUND SECURITY DEPOSIT FROM PAYMENT SUBMISSIONS
# ============================================================

@admin_required
def admin_refund_payment(request, payment_id):
    payment = get_object_or_404(
        Payment.objects.select_related('member', 'due'),
        id=payment_id
    )

    if request.method != 'POST':
        return redirect('payments:admin_payments_list')

    due = payment.due

    # =========================================================
    # ADMIN-CREATED OTHER HOA FEE REFUND
    # =========================================================
    if due and due.is_additional_fee and due.is_refundable:
        if not due.is_paid or payment.status != PaymentStatus.VERIFIED:
            messages.error(request, "Only verified, paid Other HOA Fees can be refunded.")
            return redirect('payments:admin_payments_list')

        if AdditionalFeeRefund.objects.filter(
            due=due,
            status__in=[
                AdditionalFeeRefund.Status.PENDING,
                AdditionalFeeRefund.Status.REFUNDED,
            ],
        ).exists():
            messages.warning(request, "A refund is already pending or completed for this Other HOA Fee.")
            return redirect('payments:admin_payments_list')

        refund_amount = Decimal(str(due.amount or payment.amount_paid or 0)).quantize(Decimal("0.01"))
        if refund_amount <= Decimal("0.00"):
            messages.error(request, "The refundable amount must be greater than zero.")
            return redirect('payments:admin_payments_list')

        method = str(getattr(payment, "payment_method", "") or "").strip().upper()

        if method == "CASH":
            refund = AdditionalFeeRefund.objects.create(
                due=due,
                payment=payment,
                amount=refund_amount,
                method=AdditionalFeeRefund.Method.CASH,
                status=AdditionalFeeRefund.Status.REFUNDED,
                reference=(request.POST.get("reference") or payment.reference_number or "").strip()[:150],
                remarks=(request.POST.get("remarks") or "Cash refund recorded by admin.").strip(),
                created_by=request.user,
                refunded_at=timezone.now(),
            )
            Activity.objects.create(
                user=payment.member,
                activity_type="REFUND",
                title="Other HOA Fee Refunded",
                description=f"Your Other HOA Fee '{due.get_fee_name_display() or due.description or 'Other HOA Fee'}' of PHP {refund_amount:,.2f} was refunded in cash.",
                status="Refunded",
            )
            notify_user(
                payment.member,
                "Other HOA Fee refunded",
                f"Your refundable HOA fee of PHP {refund_amount:,.2f} has been returned in cash.",
                "/payments/",
            )
            notify_admins(
                "Other HOA Fee refunded",
                f"{payment.member.get_full_name() or payment.member.username}'s Other HOA Fee refund of PHP {refund_amount:,.2f} was recorded as cash.",
                "/payments/admin/submissions/",
            )
            messages.success(request, f"Cash refund of PHP {refund_amount:,.2f} recorded.")
            return redirect(f"{reverse('payments:admin_payments_list')}?status=TO_REFUND")

        # PayMongo refund: locate the confirmed original payment transaction.
        paymongo_tx = (
            PayMongoTransaction.objects
            .filter(
                due=due,
                member=payment.member,
                status=PayMongoTransactionStatus.PAID,
            )
            .exclude(payment_id__isnull=True)
            .exclude(payment_id="")
            .order_by("-date_paid", "-id")
            .first()
        )
        if not settings.PAYMONGO_SECRET_KEY:
            messages.error(request, "PayMongo is not configured. No refund was sent.")
            return redirect(f"{reverse('payments:admin_payments_list')}?status=TO_REFUND")
        if not paymongo_tx:
            messages.error(request, "The original successful PayMongo payment could not be found for this due. No refund was sent.")
            return redirect(f"{reverse('payments:admin_payments_list')}?status=TO_REFUND")

        try:
            response = requests.post(
                "https://api.paymongo.com/v1/refunds",
                auth=(settings.PAYMONGO_SECRET_KEY, ""),
                json={"data": {"attributes": {
                    "amount": int(refund_amount * 100),
                    "payment_id": paymongo_tx.payment_id,
                    "reason": "requested_by_customer",
                }}},
                timeout=30,
            )
            response_data = response.json() if response.content else {}
        except (requests.RequestException, ValueError):
            messages.error(request, "Unable to contact PayMongo. No refund was recorded as successful; please verify PayMongo before retrying.")
            return redirect(f"{reverse('payments:admin_payments_list')}?status=TO_REFUND")

        if response.status_code >= 400:
            detail = response_data.get("errors", [{}])[0].get("detail", "PayMongo rejected the refund request.")
            messages.error(request, detail)
            return redirect(f"{reverse('payments:admin_payments_list')}?status=TO_REFUND")

        refund_data = response_data.get("data", {})
        refund_id = refund_data.get("id")
        refund_status = str(refund_data.get("attributes", {}).get("status", "")).lower()
        if not refund_id:
            messages.error(request, "PayMongo did not return a refund ID. Please check PayMongo before retrying.")
            return redirect(f"{reverse('payments:admin_payments_list')}?status=TO_REFUND")

        AdditionalFeeRefund.objects.create(
            due=due,
            payment=payment,
            amount=refund_amount,
            method=AdditionalFeeRefund.Method.PAYMONGO,
            status=(
                AdditionalFeeRefund.Status.REFUNDED
                if refund_status == "succeeded"
                else AdditionalFeeRefund.Status.PENDING
            ),
            reference=refund_id,
            paymongo_refund_id=refund_id,
            remarks=f"PayMongo refund request status: {refund_status or 'pending'}.",
            created_by=request.user,
            refunded_at=timezone.now() if refund_status == "succeeded" else None,
        )
        if refund_status == "succeeded":
            messages.success(request, f"PayMongo refund of PHP {refund_amount:,.2f} succeeded.")
        else:
            messages.info(request, f"PayMongo refund request submitted (ID: {refund_id}). The status will update when PayMongo confirms it.")
        return redirect(f"{reverse('payments:admin_payments_list')}?status=TO_REFUND")

    if not due or not due.description:
        messages.error(
            request,
            "This payment is not linked to a refundable security deposit."
        )
        return redirect('payments:admin_payments_list')

    description = due.description

    # =========================================================
    # BORROW REQUEST / ASSET SECURITY DEPOSIT
    # =========================================================
    borrow_match = re.search(
        r"Borrow Request #(\d+)$",
        description
    )

    if borrow_match:
        borrow_request_id = int(borrow_match.group(1))

        borrow_request = (
            BorrowRequest.objects
            .filter(
                id=borrow_request_id,
                member=payment.member,
                fee_type="SECURITY_DEPOSIT",
            )
            .first()
        )

        if not borrow_request:
            messages.error(
                request,
                "This payment is not a valid asset security deposit."
            )
            return redirect('payments:admin_payments_list')

        from assets.views import admin_refund_deposit

        return admin_refund_deposit(
            request,
            borrow_request.id
        )

    # =========================================================
    # BOOKING REQUEST / FACILITY SECURITY DEPOSIT
    # =========================================================
    booking_match = re.search(
        r"^Facility booking: (.+?) on (\d{4}-\d{2}-\d{2}) \((.+?)\)$",
        description
    )

    if booking_match:
        amenity_name = booking_match.group(1)
        booking_date = booking_match.group(2)
        booking_time = booking_match.group(3)

        bookings = (
            Booking.objects
            .filter(
                member=payment.member,
                amenity__name=amenity_name,
                booking_date=booking_date,
                status__in=['APPROVED', 'CANCELLED'],
            )
            .select_related('amenity')
            .order_by('-id')
        )

        matched_booking = None

        for booking in bookings:
            expected_description = (
                f"Facility booking: "
                f"{booking.amenity.name} "
                f"on "
                f"{booking.booking_date} "
                f"({booking.time_range_display()})"
            )

            if (
                description == expected_description
                and booking.time_range_display() == booking_time
            ):
                matched_booking = booking
                break

        if not matched_booking:
            messages.error(
                request,
                "This payment is not a valid facility security deposit."
            )
            return redirect('payments:admin_payments_list')

        from bookings.views import admin_return_deposit

        return admin_return_deposit(
            request,
            matched_booking.id
        )

    messages.error(
        request,
        "Only refundable security deposits can be refunded."
    )

    return redirect('payments:admin_payments_list')



# --- SECTION: Admin — Payment Settings ---
# Purpose: Admin configures monthly dues calculation settings.

@admin_required
def admin_payment_settings(request):
    settings_obj = PaymentSettings.get()

    if request.method == 'POST':
        form = PaymentSettingsForm(
            request.POST,
            request.FILES,
            instance=settings_obj
        )

        if form.is_valid():

            # Save the new admin settings first.
            form.save()

            # Automatically update existing unpaid monthly dues.
            updated_count = (
                update_unpaid_monthly_dues()
                + update_unpaid_tenant_monthly_dues()
            )

            if updated_count:
                messages.success(
                    request,
                    (
                        f"Payment settings updated successfully. "
                        f"{updated_count} unpaid monthly due(s) "
                        f"were automatically updated."
                    )
                )
            else:
                messages.success(
                    request,
                    "Payment settings updated successfully."
                )

            return redirect('payments:admin_payment_settings')

    else:
        form = PaymentSettingsForm(instance=settings_obj)

    return render(
        request,
        'payments/admin_payment_settings.html',
        {'form': form}
    )


@admin_required
def admin_generate_monthly_dues(request):
    """Admin triggers monthly dues for all approved homeowners and tenants."""
    if request.method == 'POST':
        homeowner_created, homeowner_message = generate_monthly_dues()
        tenant_created, tenant_message = generate_tenant_monthly_dues()
        message = f"{homeowner_message} {tenant_message}"
        if homeowner_created + tenant_created:
            messages.success(request, message)
        else:
            messages.warning(request, message)
    return redirect('payments:admin_dues_list')


# --- SECTION: Admin — Bulk Archive / Restore Dues ---

@admin_required
def admin_due_bulk_archive(request):
    """Bulk-archive selected dues without deleting or changing payment/refund data."""
    if request.method != 'POST':
        return redirect('payments:admin_dues_list')

    due_ids = request.POST.getlist('due_ids')
    if not due_ids:
        messages.warning(request, "Select at least one due record to archive.")
        return redirect('payments:admin_dues_list')

    eligible = Due.objects.filter(
        id__in=due_ids,
        is_archived=False,
        is_paid=True,
    )
    updated = eligible.update(is_archived=True)
    blocked = Due.objects.filter(
        id__in=due_ids,
        is_archived=False,
        is_paid=False,
    ).count()

    if updated:
        messages.success(request, f"{updated} paid due record(s) archived. Payment and refund records were not changed.")
    if blocked:
        messages.warning(request, f"{blocked} unpaid due record(s) were not archived. Only paid dues can be archived.")
    if not updated and not blocked:
        messages.warning(request, "No eligible active paid due records were selected.")

    return redirect('payments:admin_dues_list')


@admin_required
def admin_due_bulk_restore(request):
    """Bulk-restore selected archived dues without changing payment/refund data."""
    if request.method != 'POST':
        return redirect(f"{reverse('payments:admin_dues_list')}?view=archived")

    due_ids = request.POST.getlist('due_ids')
    if not due_ids:
        messages.warning(request, "Select at least one archived due record to restore.")
        return redirect(f"{reverse('payments:admin_dues_list')}?view=archived")

    updated = Due.objects.filter(
        id__in=due_ids,
        is_archived=True,
    ).update(is_archived=False)

    if updated:
        messages.success(request, f"{updated} due record(s) restored. Payment and refund records were not changed.")
    else:
        messages.warning(request, "No archived due records were selected.")

    return redirect(f"{reverse('payments:admin_dues_list')}?view=archived")