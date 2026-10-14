"""
FILE: payments/views.py
WHAT IT IS: View functions for the payments app
WHAT IT DOES: Handles dues management, payment submission, and admin verification
WHY IT EXISTS: Each URL needs a view to process the request and return a response.

Views defined here:
  --- Member views ---
  my_payments          → member sees their dues and payment history
  payment_submit       → member uploads proof of payment for a due

  --- Admin views ---
  admin_dues_list      → admin sees all dues across all members
  admin_due_create     → admin creates a new due for a member
  admin_due_archive    → admin archives a due
  admin_due_restore    → admin restores an archived due
  admin_payments_list  → admin sees all submitted payments
  admin_verify_payment → admin verifies a payment (marks due as paid)
  admin_reject_payment → admin rejects a payment (member must resubmit)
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
import hmac
import hashlib
import requests
import re
from decimal import Decimal, InvalidOperation

from activity.models import Activity
from bookings.models import Booking, BookingStatus
from bookings.views import get_booking_refund_target

from .models import Due, DueType, PayMongoTransaction, PayMongoTransactionStatus, Payment, PaymentStatus, PaymentSettings
from assets.models import BorrowRequest, FeeStatus
from .forms import DueForm, PaymentSubmitForm, PaymentReviewForm, PaymentRejectForm, PaymentSettingsForm
from .services import (
    generate_monthly_dues,
    generate_future_monthly_dues_for_member,
    update_unpaid_monthly_dues,
    update_member_good_standing,
    refresh_good_standing_for_all_members,
)
from accounts.models import UserRole, CustomUser
from community.services import notify_admins, notify_user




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
    Automatically generate monthly dues when the configured
    Monthly Due Day is reached.
    """
    today = timezone.localdate()
    settings_obj = PaymentSettings.get()

    # Only generate on the configured day.
    if today.day != settings_obj.monthly_due_day:
        return

    generate_monthly_dues(billing_date=today)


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
                f"Amenity booking: {booking.amenity.name} "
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
    # ---------------------------------------------------------
    borrow_request_ids = []
    amenity_refund_keys = set()

    for due in paid_dues:
        description = (due.description or '').strip()
        borrow_match = re.search(r'Borrow Request #(\d+)', description)
        if borrow_match:
            borrow_request_ids.append(int(borrow_match.group(1)))

        booking_match = re.match(
            r'^Amenity booking: (.+?) on (\d{4}-\d{2}-\d{2}) \((.+?)\)$',
            description,
        )
        if booking_match:
            amenity_refund_keys.add((
                booking_match.group(1).strip(),
                booking_match.group(2),
                re.sub(r'\s+', ' ', booking_match.group(3).strip()),
            ))

    asset_refunds = {}
    if borrow_request_ids:
        asset_refund_qs = BorrowRequest.objects.filter(
            id__in=borrow_request_ids,
            member=user,
            fee_type='SECURITY_DEPOSIT',
            fee_status__in=[FeeStatus.RETURNED, FeeStatus.REFUNDED],
            deposit_returned_at__isnull=False,
        )
        asset_refunds = {item.id: item for item in asset_refund_qs}

    amenity_refund_lookup = {}
    if amenity_refund_keys:
        amenity_names = {key[0] for key in amenity_refund_keys}
        booking_dates = {key[1] for key in amenity_refund_keys}
        amenity_refunds = (
            Booking.objects
            .filter(
                member=user,
                deposit_status__in=['RETURNED', 'REFUNDED'],
                deposit_returned_at__isnull=False,
                amenity__name__in=amenity_names,
                booking_date__in=booking_dates,
            )
            .select_related('amenity')
            .order_by('-id')
        )
        for booking in amenity_refunds:
            key = (
                booking.amenity.name.strip(),
                str(booking.booking_date),
                re.sub(r'\s+', ' ', booking.time_range_display().strip()),
            )
            # Keep the newest matching booking if duplicates exist.
            amenity_refund_lookup.setdefault(key, booking)

    for due in paid_dues:
        description = (due.description or '').strip()
        refund_info = None

        borrow_match = re.search(r'Borrow Request #(\d+)', description)
        if borrow_match:
            asset_refund = asset_refunds.get(int(borrow_match.group(1)))
            if asset_refund:
                refund_info = {
                    'status': 'Refunded',
                    'amount': asset_refund.fee_amount,
                    'method': asset_refund.deposit_return_method or 'PayMongo',
                    'reference': asset_refund.deposit_return_reference or '',
                    'date': asset_refund.deposit_returned_at,
                    'remarks': asset_refund.deposit_return_remarks or '',
                }

        if refund_info is None:
            booking_match = re.match(
                r'^Amenity booking: (.+?) on (\d{4}-\d{2}-\d{2}) \((.+?)\)$',
                description,
            )
            if booking_match:
                key = (
                    booking_match.group(1).strip(),
                    booking_match.group(2),
                    re.sub(r'\s+', ' ', booking_match.group(3).strip()),
                )
                booking = amenity_refund_lookup.get(key)
                if booking:
                    refund_info = {
                        'status': 'Refunded',
                        'amount': (
                            booking.deposit_refunded_amount
                            if booking.deposit_refunded_amount is not None
                            else get_booking_refund_target(booking)
                        ),
                        'method': booking.deposit_return_method or 'PayMongo',
                        'reference': booking.deposit_return_reference or '',
                        'date': booking.deposit_returned_at,
                        'remarks': booking.deposit_return_remarks or '',
                    }

        due.refund_info = refund_info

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

    
# --- SECTION: Member — Submit Payment ---
# Purpose: Member uploads proof of payment for a specific due.

@login_required
def payment_submit(request, due_id):
    """
    Shows the payment submission form for a specific due.

    GET  → Show the form pre-filled with the due amount
    POST → Validate and save the payment submission

    IMPORTANT: We verify the due belongs to the logged-in member
               before allowing them to submit a payment for it.
    """

    # get_object_or_404 ensures the due exists AND belongs to this member
    # IMPORTANT: If member tries to pay someone else's due, they get a 404
    due = get_object_or_404(Due, id=due_id, member=request.user, is_paid=False)

    # Block resubmission if there's already a PENDING payment for this due
    pending_payment = Payment.objects.filter(due=due, status=PaymentStatus.PENDING).first()
    if pending_payment:
        messages.warning(
            request,
            "You already have a payment pending verification for this due. "
            "Please wait for the admin to review it."
        )
        return redirect('payments:my_payments')

    if request.method == 'POST':
        form = PaymentSubmitForm(request.POST, request.FILES)

        if form.is_valid():
            payment = form.save(commit=False)
            payment.due    = due
            payment.member = request.user
            payment.status = PaymentStatus.PENDING
            payment.save()

            messages.success(
                request,
                "Your payment has been submitted. "
                "The admin will verify it shortly."
            )
            notify_admins(
                "Payment proof submitted",
                f"{request.user.get_full_name() or request.user.username} submitted proof for {due.get_due_type_display()}.",
                '/payments/admin/submissions/',
            )
            return redirect('payments:my_payments')

    else:
        # Pre-fill the amount with what they owe
        form = PaymentSubmitForm(initial={'amount_paid': due.amount})

    return render(request, 'payments/payment_submit.html', {
        'form':             form,
        'due':              due,
        'payment_settings': PaymentSettings.get(),
    })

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
                        "name": due.get_due_type_display(),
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

    # Prevent online payment if a selected due already has
    # a manual payment awaiting admin verification.
    pending_manual_dues = [
        due for due in dues
        if due.payments.filter(status=PaymentStatus.PENDING).exists()
    ]

    if pending_manual_dues:
        messages.error(
            request,
            "One or more selected monthly dues already have a payment "
            "pending verification. Please wait for the admin to review "
            "them before paying online."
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
        # Find original PayMongo transactionf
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

            if candidate.total_fee != paymongo_transaction.amount:
                continue

            expected_description = (
                f"Amenity booking: "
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

        pending_qs = (
            PayMongoTransaction.objects
            .select_for_update()
            .filter(status=PayMongoTransactionStatus.PENDING)
            .select_related("member", "due")
            .order_by("-date_created")
        )

        # Do not guess which member paid. For payment.paid we need an
        # exact amount and billing email, and we only accept the match when
        # exactly one pending transaction qualifies.
        if amount is not None and payment_email:
            pending_matches = list(
                pending_qs
                .filter(
                    amount=amount,
                    member__email__iexact=payment_email
                )[:2]
            )
            transaction = (
                pending_matches[0]
                if len(pending_matches) == 1
                else None
            )
        else:
            transaction = None

        if transaction:
            checkout_id = transaction.checkout_session_id
            due_id = str(transaction.due_id)

        print(
            "PAYMONGO PAYMENT EVENT:",
            event_type,
            payment_id,
            "matched_transaction=",
            transaction.id if transaction else None
        )

    if not transaction:
        print(
            "PAYMONGO PAYMENT: Transaction not found",
            checkout_id or payment_id
        )

        # Acknowledge the webhook so PayMongo does not repeatedly retry an
        # event that we cannot safely associate with a local transaction.
        return JsonResponse(
            {"received": True, "matched": False},
            status=200
        )

    # Prevent duplicate processing.
    if transaction.status == PayMongoTransactionStatus.PAID:

        # Still save payment_id if an older transaction
        # somehow became PAID without it.
        if not transaction.payment_id and payment_id:
            transaction.payment_id = payment_id
            transaction.save(
                update_fields=["payment_id"]
            )

        return JsonResponse(
            {"received": True},
            status=200
        )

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

    # =========================================================
    # MARK BORROW REQUEST FEE AS PAID
    # =========================================================

    borrow_request = None

    match = re.search(
        r"Borrow Request #(\d+)$",
        transaction.due.description or ""
    )

    if match:
        borrow_request_id = match.group(1)

        borrow_request = (
            BorrowRequest.objects
            .filter(
                id=borrow_request_id,
                member=transaction.member,
                fee_amount=transaction.amount,
                fee_status=FeeStatus.PENDING
            )
            .first()
        )

    if borrow_request:
        borrow_request.fee_status = FeeStatus.PAID

        borrow_request.save(
            update_fields=["fee_status"]
        )
        
# =========================================================
# MARK BOOKING SECURITY DEPOSIT AS PENDING
# =========================================================

    booking_match = re.search(
        r'^Amenity booking: (.+?) on (\d{4}-\d{2}-\d{2}) \((.+?)\)$',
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
                total_fee=transaction.amount,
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

    if status_filter == 'paid':
        dues_qs = dues_qs.filter(is_paid=True)
    elif status_filter == 'unpaid':
        dues_qs = dues_qs.filter(is_paid=False)

    paginator = Paginator(dues_qs, 10)
    page_obj = paginator.get_page(request.GET.get('page'))

    refund_info = {}

    for due in page_obj.object_list:
        description = due.description or ''
        info = None

        # Asset security-deposit refund
        borrow_match = re.search(
            r'Borrow Request #(\d+)',
            description
        )

        if borrow_match:
            borrow_request_id = int(borrow_match.group(1))

            asset_refund = (
                BorrowRequest.objects
                .filter(
                    id=borrow_request_id,
                    member=due.member,
                    fee_type='SECURITY_DEPOSIT',
                    fee_status__in=[
                        FeeStatus.RETURNED,
                        FeeStatus.REFUNDED,
                    ],
                    deposit_returned_at__isnull=False,
                )
                .first()
            )

            if asset_refund:
                info = {
                    'status': 'Refunded',
                    'method': asset_refund.deposit_return_method or '',
                    'reference': asset_refund.deposit_return_reference or '',
                    'date': asset_refund.deposit_returned_at,
                    'remarks': asset_refund.deposit_return_remarks or '',
                }

        # Amenity booking deposit refund
        if info is None:
            booking_match = re.search(
                r'^Amenity booking: (.+?) on (\d{4}-\d{2}-\d{2}) \((.+?)\)$',
                description
            )

            if booking_match:
                amenity_name = booking_match.group(1)
                booking_date = booking_match.group(2)
                booking_time = booking_match.group(3)

                booking_refunds = (
                    Booking.objects
                    .filter(
                        member=due.member,
                        amenity__name=amenity_name,
                        booking_date=booking_date,
                        deposit_status='RETURNED',
                        deposit_returned_at__isnull=False,
                    )
                    .order_by('-id')
                )

                for booking in booking_refunds:
                    if booking.time_range_display() == booking_time:
                        info = {
                            'status': 'Refunded',
                            'method': booking.deposit_return_method or '',
                            'reference': booking.deposit_return_reference or '',
                            'date': booking.deposit_returned_at,
                            'remarks': booking.deposit_return_remarks or '',
                        }
                        break

        due.refund_info = info

        if info is not None:
            refund_info[due.id] = info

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


# --- SECTION: Admin — Create Due ---

@admin_required
def admin_due_create(request):
    """Admin creates a new due record for a specific member."""

    if request.method == 'POST':
        form = DueForm(request.POST)
        if form.is_valid():
            created_due = form.save()

            Activity.objects.create(
                user=created_due.member,
                activity_type='DUES',
                title='New Due Posted',
                description=(
                    f'A new {created_due.get_due_type_display()} '
                    f'due of PHP {created_due.amount} has been posted '
                    f'to your account.'
                ),
                status='Unpaid',
            )

            update_member_good_standing(created_due.member)
            
            notify_user(
                form.cleaned_data['member'],
                "New due posted",
                f"A {form.cleaned_data['due_type']} due has been posted to your account.",
                '/payments/',
            )
            messages.success(request, "Due created successfully.")
            return redirect('payments:admin_dues_list')
    else:
        form = DueForm()

    return render(request, 'payments/admin_due_form.html', {
        'form':       form,
        'form_title': 'Create Monthly/Special Due',
    })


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


@admin_required
def admin_payments_list(request):
    """Admin views active or archived payment submissions."""

    status_filter = request.GET.get('status', '')
    show_archived = request.GET.get('view') == 'archived'

    payments_qs = (
        Payment.objects
        .filter(is_archived=show_archived)
        .select_related('member', 'due')
        .order_by('-date_submitted')
    )

    if status_filter:
        payments_qs = payments_qs.filter(status=status_filter)

    paginator = Paginator(payments_qs, 10)
    page_obj = paginator.get_page(request.GET.get('page'))

    # ============================================================
    # CHECK WHICH PAYMENTS ARE REFUNDABLE
    # ============================================================

    for payment in page_obj:

        payment.can_refund = False
        payment.refund_type = None
        payment.refund_amount = Decimal('0.00')

        due = payment.due

        if not due or not due.description:
            continue

        # ========================================================
        # ASSET / BORROW REQUEST SECURITY DEPOSIT
        # ========================================================

        borrow_match = re.search(
            r"Borrow Request #(\d+)$",
            due.description or ""
        )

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

                # ACTUAL SECURITY DEPOSIT AMOUNT
                payment.refund_amount = Decimal(
                    str(borrow_request.fee_amount or 0)
                )

                continue

        # ========================================================
        # FACILITY / BOOKING REQUEST SECURITY DEPOSIT
        # ========================================================

        booking_match = re.search(
            r"^Amenity booking: (.+?) on (\d{4}-\d{2}-\d{2}) \((.+?)\)$",
            due.description or ""
        )

        if booking_match:

            amenity_name = booking_match.group(1)
            booking_date = booking_match.group(2)
            booking_time = booking_match.group(3)

            booking = (
                Booking.objects
                .filter(
                    member=payment.member,
                    amenity__name=amenity_name,
                    booking_date=booking_date,
                    status__in=[
                        BookingStatus.APPROVED,
                        BookingStatus.CANCELLED,
                    ],
                )
                .select_related('amenity')
                .order_by('-id')
                .first()
            )

            if (
                booking
                and booking.time_range_display() == booking_time
                and not booking.deposit_return_reference
            ):
                payment.can_refund = True
                payment.refund_type = "Facility Booking Refund"
                payment.refund_amount = get_booking_refund_target(booking)
                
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
        r"^Amenity booking: (.+?) on (\d{4}-\d{2}-\d{2}) \((.+?)\)$"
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
        r"^Amenity booking: (.+?) on (\d{4}-\d{2}-\d{2}) \((.+?)\)$",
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
                f"Amenity booking: "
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

# --- SECTION: Admin — Verify Payment ---
# Purpose: Admin confirms the payment proof is valid and marks the due as paid.

@admin_required
def admin_verify_payment(request, payment_id):
    """
    Admin verifies a payment submission.
    Sets payment status to VERIFIED and marks the due as paid.
    """
    payment = get_object_or_404(Payment, id=payment_id, status=PaymentStatus.PENDING)

    if request.method == 'POST':
        form = PaymentReviewForm(request.POST, instance=payment)
        if form.is_valid():
            verified_payment = form.save(commit=False)
            verified_payment.status        = PaymentStatus.VERIFIED
            verified_payment.date_reviewed = timezone.now()
            verified_payment.save()
            
            Activity.objects.create(
                user=payment.member,
                activity_type='PAYMENT',
                title='Payment Verified',
                description=(
                    f'Your payment of PHP {payment.amount_paid} '
                    f'for {payment.due.get_due_type_display()} '
                    f'was verified by the admin.'
                ),
                status='Verified',
            )

            # Mark the due as paid now that payment is verified
            due = payment.due
            due.is_paid = True
            due.save()
            update_member_good_standing(due.member)

            messages.success(
                request,
                f"Payment by {payment.member.get_full_name() or payment.member.username} "
                f"has been verified. Due marked as paid."
            )
            notify_user(
                payment.member,
                "Payment verified",
                f"Your payment for {due.get_due_type_display()} has been verified.",
                '/payments/',
            )
            notify_admins(
                "Payment received",
                (
                    f"{payment.member.get_full_name() or payment.member.username} "
                    f"successfully paid ₱{payment.amount_paid:.2f}."
                ),
                "/payments/admin/submissions/",
            )

    return redirect('payments:admin_payments_list')


# --- SECTION: Admin — Payment Settings ---
# Purpose: Admin configures the GCash/bank account info shown to members when they pay.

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
            updated_count = update_unpaid_monthly_dues()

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

# --- SECTION: Admin — Reject Payment ---
# Purpose: Admin rejects the payment submission — member must resubmit.

@admin_required
def admin_reject_payment(request, payment_id):
    """
    Admin rejects a payment submission.
    The due remains unpaid. Member will need to resubmit.
    """
    payment = get_object_or_404(Payment, id=payment_id, status=PaymentStatus.PENDING)

    if request.method == 'POST':
        form = PaymentRejectForm(request.POST, instance=payment)
        if form.is_valid():
            rejected_payment = form.save(commit=False)
            rejected_payment.status        = PaymentStatus.REJECTED
            rejected_payment.date_reviewed = timezone.now()
            rejected_payment.save()
            
            Activity.objects.create(
                user=payment.member,
                activity_type='PAYMENT',
                title='Payment Rejected',
                description=(
                    f'Your payment of PHP {payment.amount_paid} '
                    f'for {payment.due.get_due_type_display()} '
                    f'was rejected by the admin.'
                ),
                status='Rejected',
            )

            messages.warning(
                request,
                f"Payment by {payment.member.get_full_name() or payment.member.username} "
                f"has been rejected."
            )
            notify_user(
                payment.member,
                "Payment rejected",
                rejected_payment.admin_remarks or "Your payment proof was rejected. Please resubmit.",
                '/payments/',
            )

    return redirect('payments:admin_payments_list')


@admin_required
def admin_generate_monthly_dues(request):
    """Admin triggers automated monthly dues for all approved homeowner households."""
    if request.method == 'POST':
        created, message = generate_monthly_dues()
        if created:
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
