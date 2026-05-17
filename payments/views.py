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
  admin_due_delete     → admin deletes a due
  admin_payments_list  → admin sees all submitted payments
  admin_verify_payment → admin verifies a payment (marks due as paid)
  admin_reject_payment → admin rejects a payment (member must resubmit)
"""

from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.utils import timezone
from django.core.paginator import Paginator

from .models import Due, DueType, Payment, PaymentStatus, PaymentSettings
from .forms import DueForm, PaymentSubmitForm, PaymentReviewForm, PaymentRejectForm, PaymentSettingsForm
from .services import generate_monthly_dues, update_member_good_standing, refresh_good_standing_for_all_members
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


# ============================================================
# MEMBER VIEWS
# ============================================================

# --- SECTION: Member — My Payments ---
# Purpose: Member views all their dues and past payment submissions.

@login_required
def my_payments(request):
    """
    Shows the logged-in member:
      - Their unpaid dues (with a Pay Now button for each)
      - Their paid dues
      - Their payment submission history

    IMPORTANT: Members only see their OWN dues and payments.
               We filter by request.user — never allow a user ID in the URL here.
    """
    user = request.user

    # Get all dues for this member
    unpaid_dues = Due.objects.filter(member=user, is_paid=False).order_by('due_date')
    paid_dues   = Due.objects.filter(member=user, is_paid=True).order_by('-due_date')

    # Get this member's payment submission history
    payment_history = Payment.objects.filter(member=user).order_by('-date_submitted')

    # Check if member is delinquent (has overdue unpaid dues)
    # IMPORTANT: This flag is shown as a warning on their page
    is_delinquent = any(due.is_overdue() for due in unpaid_dues)
    update_member_good_standing(user)

    return render(request, 'payments/my_payments.html', {
        'unpaid_dues':     unpaid_dues,
        'paid_dues':       paid_dues,
        'payment_history': payment_history,
        'is_delinquent':   is_delinquent,
    })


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
# ADMIN VIEWS
# ============================================================

# --- SECTION: Admin — All Dues ---
# Purpose: Admin sees all dues across all members with filter options.

@admin_required
def admin_dues_list(request):
    """Admin views all dues. Can filter by member or payment status."""

    member_filter = request.GET.get('member', '')
    status_filter = request.GET.get('status', '')

    dues_qs = Due.objects.select_related('member').order_by('-date_created')
    refresh_good_standing_for_all_members()

    if member_filter:
        dues_qs = dues_qs.filter(member__id=member_filter)

    if status_filter == 'paid':
        dues_qs = dues_qs.filter(is_paid=True)
    elif status_filter == 'unpaid':
        dues_qs = dues_qs.filter(is_paid=False)

    paginator = Paginator(dues_qs, 10)
    page_obj  = paginator.get_page(request.GET.get('page'))

    members = CustomUser.objects.filter(is_approved=True, is_active=True).order_by('last_name')

    return render(request, 'payments/admin_dues_list.html', {
        'dues':          page_obj,
        'page_obj':      page_obj,
        'members':       members,
        'member_filter': member_filter,
        'status_filter': status_filter,
    })


# --- SECTION: Admin — Create Due ---

@admin_required
def admin_due_create(request):
    """Admin creates a new due record for a specific member."""

    if request.method == 'POST':
        form = DueForm(request.POST)
        if form.is_valid():
            form.save()
            update_member_good_standing(form.cleaned_data['member'])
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


# --- SECTION: Admin — Delete Due ---

@admin_required
def admin_due_delete(request, due_id):
    """Admin deletes a due record."""
    due = get_object_or_404(Due, id=due_id)

    if request.method == 'POST':
        due.delete()
        update_member_good_standing(due.member)
        messages.success(request, "Due record deleted.")

    return redirect('payments:admin_dues_list')


# --- SECTION: Admin — All Payment Submissions ---
# Purpose: Admin sees all submitted payments waiting for review.

@admin_required
def admin_payments_list(request):
    """Admin views all payment submissions. Default filter shows pending ones first."""

    status_filter = request.GET.get('status', 'PENDING')

    payments_qs = Payment.objects.select_related('member', 'due').order_by('-date_submitted')

    if status_filter:
        payments_qs = payments_qs.filter(status=status_filter)

    paginator = Paginator(payments_qs, 10)
    page_obj  = paginator.get_page(request.GET.get('page'))

    return render(request, 'payments/admin_payments_list.html', {
        'payments':       page_obj,
        'page_obj':       page_obj,
        'status_choices': PaymentStatus.choices,
        'status_filter':  status_filter,
    })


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

    return redirect('payments:admin_payments_list')


# --- SECTION: Admin — Payment Settings ---
# Purpose: Admin configures the GCash/bank account info shown to members when they pay.

@admin_required
def admin_payment_settings(request):
    settings_obj = PaymentSettings.get()

    if request.method == 'POST':
        form = PaymentSettingsForm(request.POST, request.FILES, instance=settings_obj)
        if form.is_valid():
            form.save()
            messages.success(request, "Payment settings updated successfully.")
            return redirect('payments:admin_payment_settings')
    else:
        form = PaymentSettingsForm(instance=settings_obj)

    return render(request, 'payments/admin_payment_settings.html', {'form': form})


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
