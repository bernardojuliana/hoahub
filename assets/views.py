"""
FILE: assets/views.py
WHAT IT IS: Views for the assets app
WHAT IT DOES: Handles asset listings, borrowing, approvals, returns,
              fees, deposits, and damage reports
WHY IT EXISTS: Controls the asset borrowing process for members and admins
"""

from django.shortcuts import render, redirect, get_object_or_404
from django.http import HttpResponse, JsonResponse
from django.contrib.auth.decorators import login_required
from django.contrib import messages

from django.core.paginator import Paginator
from django.utils import timezone
from django.conf import settings
from django.db import transaction


import requests
from activity.models import Activity
from .models import (
    Asset,
    BorrowRequest,
    AssetStatus,
    BorrowStatus,
    FeeType,
    FeeStatus
)

from .forms import (
    AssetForm,
    BorrowRequestForm,
    AdminRemarksForm,
    AdminBorrowApprovalForm,
    DamageReportForm
)

from accounts.models import UserRole
from payments.models import Due, DueType, PayMongoTransaction, PayMongoTransactionStatus
from community.services import notify_admins, notify_user


# Admin Access
def admin_required(view_func):
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('accounts:login')

        if request.user.role != UserRole.ADMIN:
            messages.error(
                request,
                "You do not have permission to access that page."
            )
            return redirect('dashboard:home')

        return view_func(request, *args, **kwargs)

    wrapper.__name__ = view_func.__name__
    return wrapper


def auto_cancel_overdue_borrow_requests():
    """Cancel pending borrow requests starting the day after their borrow date."""

    today = timezone.localdate()

    overdue_requests = BorrowRequest.objects.select_related(
        'member', 'asset'
    ).filter(
        status=BorrowStatus.PENDING,
        borrow_date__lt=today,
        is_archived=False,
    )

    for borrow_request in overdue_requests:
        borrow_request.status = BorrowStatus.CANCELLED

        borrow_request.admin_remarks = (
            (borrow_request.admin_remarks + "\n\n")
            if borrow_request.admin_remarks else ""
        ) + (
            "Automatically cancelled because it was still pending "
            "the day after the borrow date."
        )

        borrow_request.save(
            update_fields=['status', 'admin_remarks']
        )

        Activity.objects.create(
            user=borrow_request.member,
            activity_type='ASSET',
            title='Borrow Request Automatically Cancelled',
            description=(
                f"Your request to borrow {borrow_request.asset.name} "
                f"({borrow_request.quantity_requested} unit(s)) was "
                f"automatically cancelled on {today:%b %d, %Y} "
                f"because it was not approved by the borrow date "
                f"({borrow_request.borrow_date:%b %d, %Y})."
            ),
            status='Cancelled',
        )

        notify_user(
            borrow_request.member,
            "Borrow request automatically cancelled",
            f"Your request to borrow {borrow_request.asset.name} "
            f"was automatically cancelled because it was still pending "
            f"the day after the borrow date "
            f"({borrow_request.borrow_date:%b %d, %Y}).",
            '/assets/my-requests/',
        )

        notify_admins(
            "Pending borrow request automatically cancelled",
            f"The request from "
            f"{borrow_request.member.get_full_name() or borrow_request.member.username} "
            f"for {borrow_request.asset.name} was automatically "
            f"cancelled because it was still pending the day after "
            f"the borrow date ({borrow_request.borrow_date:%b %d, %Y}).",
            '/assets/admin/borrow-requests/?status=CANCELLED',
        )
        

# Asset List
@login_required
def asset_list(request):
    category_filter = request.GET.get('category', '')

    assets = Asset.objects.all()

    if category_filter:
        assets = assets.filter(
            category=category_filter
        )

    from .models import AssetCategory

    categories = [(choice.value, choice.label) for choice in AssetCategory]

    paginator = Paginator(
        assets,
        10
    )

    page_obj = paginator.get_page(
        request.GET.get('page')
    )

    return render(
        request,
        'assets/asset_list.html',
        {
            'assets': page_obj,
            'page_obj': page_obj,
            'categories': categories,
            'selected_category': category_filter,
        }
    )


# Borrow Request
@login_required
def borrow_request_submit(request, asset_id):
    asset = get_object_or_404(
        Asset,
        id=asset_id
    )

    # Asset Availability
    if not asset.is_available():
        messages.warning(
            request,
            f"'{asset.name}' is currently not available for borrowing."
        )
        return redirect(
            'assets:asset_list'
        )

    # Overdue Payments
    has_overdue_payments = Due.objects.filter(
        member=request.user,
        is_paid=False,
        due_date__lt=timezone.localdate()
    ).exists()

    if has_overdue_payments:
        messages.error(
            request,
            "You cannot borrow assets while you have overdue payments."
        )
        return redirect(
            'assets:asset_list'
        )

    # User Role and Fee
    user_is_homeowner = (
        request.user.role == UserRole.HOMEOWNER
    )

    if user_is_homeowner:
        fee_label = 'Security Deposit'
        fee_per_unit = asset.security_deposit
        computed_type = FeeType.SECURITY_DEPOSIT

    else:
        fee_label = 'Daily Rental Fee'
        fee_per_unit = asset.rental_fee
        computed_type = FeeType.RENTAL_FEE

    # Borrow Form
    if request.method == 'POST':
        form = BorrowRequestForm(
            request.POST
        )

        if form.is_valid():
            quantity_requested = (
                form.cleaned_data['quantity_requested']
            )

            # Validate the requested rental period.
            borrow_date = form.cleaned_data.get('borrow_date')
            return_date = form.cleaned_data.get('return_date')
            if borrow_date and borrow_date < timezone.localdate():
                messages.error(
                    request,
                    "Borrow date cannot be in the past. Please select today or a future date."
                )
                return render(
                    request,
                    'assets/borrow_request_form.html',
                    {
                        'form': form,
                        'asset': asset,
                        'fee_label': fee_label,
                        'fee_per_unit': fee_per_unit,
                        'user_is_homeowner': user_is_homeowner,
                    }
                )

            if not return_date or return_date < borrow_date:
                messages.error(request, 'Please select a valid return date on or after the borrow date.')
                return render(request, 'assets/borrow_request_form.html', {
                    'form': form, 'asset': asset, 'fee_label': fee_label,
                    'fee_per_unit': fee_per_unit, 'user_is_homeowner': user_is_homeowner,
                })

            rental_days = (return_date - borrow_date).days + 1

            # Available Quantity
            if (
                quantity_requested
                > asset.quantity_available
            ):
                messages.error(
                    request,
                    f"Only {asset.quantity_available} unit(s) available. "
                    f"You requested {quantity_requested}."
                )

                return render(
                    request,
                    'assets/borrow_request_form.html',
                    {
                        'form': form,
                        'asset': asset,
                        'fee_label': fee_label,
                        'fee_per_unit': fee_per_unit,
                        'user_is_homeowner': user_is_homeowner,
                    }
                )

            # Both tenant rental fees and homeowner security deposits are
            # calculated per unit per day, using inclusive rental dates.
            total_fee = fee_per_unit * quantity_requested * rental_days

            borrow_request = form.save(
                commit=False
            )

            borrow_request.member = request.user
            borrow_request.asset = asset
            borrow_request.status = BorrowStatus.PENDING

            # Fee Details
            if total_fee > 0:
                borrow_request.fee_type = computed_type
                borrow_request.fee_amount = total_fee
                borrow_request.fee_status = FeeStatus.PENDING

            else:
                borrow_request.fee_type = ''
                borrow_request.fee_amount = 0
                borrow_request.fee_status = FeeStatus.NOT_APPLICABLE

            borrow_request.save()
            
            Activity.objects.create(
                user=request.user,
                activity_type='ASSET',
                title='Asset Borrow Request Submitted',
                description=(
                    f'Your request to borrow {asset.name} '
                    f'{quantity_requested} unit(s) was submitted.'
                ),
                status='Pending',
            )

            messages.success(
                request,
                f"Your borrow request for '{asset.name}' has been submitted. "
                f"Please wait for admin approval."
            )

            # Admin Notification
            notify_admins(
                "New asset borrow request",
                f"{request.user.get_full_name() or request.user.username} "
                f"requested {asset.name}.",
                '/assets/admin/borrow-requests/',
            )

            return redirect(
                'assets:my_borrow_requests'
            )

    else:
        form = BorrowRequestForm()

    return render(
        request,
        'assets/borrow_request_form.html',
        {
            'form': form,
            'asset': asset,
            'fee_label': fee_label,
            'fee_per_unit': fee_per_unit,
            'user_is_homeowner': user_is_homeowner,
        }
    )


def _borrow_request_can_archive(req):
    """Cancelled requests can be archived; other terminal requests must have settled fees."""
    # A cancelled request was never approved/fulfilled, so its pending fee/deposit
    # must not block archiving. Do not alter the fee or payment records themselves.
    if req.status == BorrowStatus.CANCELLED:
        return True

    if req.status in (BorrowStatus.PENDING, BorrowStatus.APPROVED, BorrowStatus.PICKED_UP):
        return False
    if req.fee_status == FeeStatus.PENDING:
        return False
    if req.fee_type == FeeType.SECURITY_DEPOSIT and req.fee_status == FeeStatus.PAID:
        return False
    return req.status in (BorrowStatus.REJECTED, BorrowStatus.RETURNED)


# My Borrow Requests
@login_required
def my_borrow_requests(request):
    auto_cancel_overdue_borrow_requests()
    viewing_archived = request.GET.get('view') == 'archived'

    if request.method == 'POST':
        action = request.POST.get('action')
        ids = request.POST.getlist('borrow_request_ids')
        owned_requests = BorrowRequest.objects.filter(member=request.user, id__in=ids)
        changed = 0

        if action == 'archive_selected' and not viewing_archived:
            for req in owned_requests.filter(is_archived=False).select_related('asset'):
                if _borrow_request_can_archive(req):
                    req.is_archived = True
                    req.save(update_fields=['is_archived'])
                    changed += 1
            if changed:
                messages.success(request, f'{changed} borrow request(s) archived. Their payment and fee records were not changed.')
            else:
                messages.warning(request, 'No selected requests are eligible to archive. Pending/approved requests and unsettled deposits cannot be archived.')
        elif action == 'restore_selected' and viewing_archived:
            changed = owned_requests.filter(is_archived=True).update(is_archived=False)
            if changed:
                messages.success(request, f'{changed} borrow request(s) restored.')
            else:
                messages.warning(request, 'No archived requests were selected.')
        else:
            messages.error(request, 'Invalid archive action.')
        return redirect(f"assets:my_borrow_requests" + ('?view=archived' if viewing_archived else ''))

    my_requests_qs = BorrowRequest.objects.filter(
        member=request.user, is_archived=viewing_archived
    ).select_related('asset').order_by('-date_requested')

    paginator = Paginator(my_requests_qs, 10)
    page_obj = paginator.get_page(request.GET.get('page'))

    for req in page_obj:
        req.can_archive = _borrow_request_can_archive(req)
        req.payment_due = Due.objects.filter(
            member=request.user,
            due_type=DueType.BORROW,
            description=(f"Asset borrowing payment - {req.asset.name} - Borrow Request #{req.id}"),
            is_paid=False,
        ).first()

    return render(
        request,
        'assets/my_borrow_requests.html',
        {'borrow_requests': page_obj, 'page_obj': page_obj, 'viewing_archived': viewing_archived}
    )

# Damage Report
@login_required
def damage_report_submit(request, borrow_request_id):
    modal_mode = request.GET.get('modal') == '1' or request.POST.get('modal') == '1'

    borrow_request = get_object_or_404(
        BorrowRequest,
        id=borrow_request_id,
        member=request.user,
        status=BorrowStatus.PICKED_UP
    )

    # If a report already exists, notify the parent page when opened in a modal.
    if hasattr(borrow_request, 'damage_report'):
        message = "A damage report has already been filed for this request."
        if modal_mode:
            return JsonResponse({
                "success": False,
                "already_filed": True,
                "message": message,
            }, status=409)
        messages.warning(request, message)
        return redirect('assets:my_borrow_requests')

    if request.method == 'POST':
        form = DamageReportForm(request.POST, request.FILES)

        if form.is_valid():
            damage_report = form.save(commit=False)
            damage_report.borrow_request = borrow_request
            damage_report.save()

            messages.success(
                request,
                "Damage report submitted. The admin has been notified."
            )

            notify_admins(
                "Asset damage reported",
                f"{request.user.get_full_name() or request.user.username} "
                f"reported damage for {borrow_request.asset.name}.",
                f"/assets/admin/borrow-requests/?damage={borrow_request.id}",
            )

            # The native Bootstrap modal submits with fetch(), so return JSON
            # instead of iframe postMessage HTML. The frontend reloads the list
            # after a confirmed successful save.
            if modal_mode:
                return JsonResponse({
                    "success": True,
                    "message": "Damage report submitted successfully.",
                    "borrow_request_id": borrow_request.id,
                }, status=201)

            return redirect('assets:my_borrow_requests')
    else:
        form = DamageReportForm()

    return render(
        request,
        'assets/damage_report_form.html',
        {
            'form': form,
            'borrow_request': borrow_request,
            'modal_mode': modal_mode,
        }
    )

# Admin Asset List
@admin_required
def admin_asset_list(request):
    assets_qs = Asset.objects.all()

    paginator = Paginator(
        assets_qs,
        10
    )

    page_obj = paginator.get_page(
        request.GET.get('page')
    )

    return render(
        request,
        'assets/admin_asset_list.html',
        {
            'assets': page_obj,
            'page_obj': page_obj,
        }
    )


# Add Asset
@admin_required
def admin_asset_add(request):
    if request.method == 'POST':
        form = AssetForm(
            request.POST,
            request.FILES
        )

        if form.is_valid():
            form.save()

            messages.success(
                request,
                "Asset added successfully."
            )

            return redirect(
                'assets:admin_asset_list'
            )

    else:
        form = AssetForm()

    return render(
        request,
        'assets/admin_asset_form.html',
        {
            'form': form,
            'form_title': 'Add New Asset',
        }
    )


# Edit Asset
@admin_required
def admin_asset_edit(
    request,
    asset_id
):
    asset = get_object_or_404(
        Asset,
        id=asset_id
    )

    if request.method == 'POST':
        form = AssetForm(
            request.POST,
            request.FILES,
            instance=asset
        )

        if form.is_valid():
            form.save()

            messages.success(
                request,
                f"'{asset.name}' updated successfully."
            )

            return redirect(
                'assets:admin_asset_list'
            )

    else:
        form = AssetForm(
            instance=asset
        )

    return render(
        request,
        'assets/admin_asset_form.html',
        {
            'form': form,
            'form_title': f'Edit Asset: {asset.name}',
            'asset': asset,
        }
    )


# Delete Asset
@admin_required
def admin_asset_delete(
    request,
    asset_id
):
    asset = get_object_or_404(
        Asset,
        id=asset_id
    )

    if request.method == 'POST':
        asset_name = asset.name

        asset.delete()

        messages.success(
            request,
            f"'{asset_name}' has been removed from the inventory."
        )

        return redirect(
            'assets:admin_asset_list'
        )

    return redirect(
        'assets:admin_asset_list'
    )


# Admin Borrow Requests
@admin_required
def admin_borrow_requests(request):
    auto_cancel_overdue_borrow_requests()
    status_filter = request.GET.get('status', '')
    viewing_archived = request.GET.get('view') == 'archived'

    if request.method == 'POST':
        action = request.POST.get('action')
        ids = request.POST.getlist('borrow_request_ids')
        selected = BorrowRequest.objects.filter(id__in=ids)
        changed = 0

        if action == 'archive_selected' and not viewing_archived:
            for req in selected.filter(is_archived=False).select_related('asset', 'member'):
                if _borrow_request_can_archive(req):
                    req.is_archived = True
                    req.save(update_fields=['is_archived'])
                    changed += 1
            if changed:
                messages.success(request, f'{changed} borrow request(s) archived. Payment and fee records remain unchanged.')
            else:
                messages.warning(request, 'No selected requests are eligible to archive. Pending/approved requests and unsettled deposits cannot be archived.')
        elif action == 'restore_selected' and viewing_archived:
            changed = selected.filter(is_archived=True).update(is_archived=False)
            if changed:
                messages.success(request, f'{changed} borrow request(s) restored.')
            else:
                messages.warning(request, 'No archived requests were selected.')
        else:
            messages.error(request, 'Invalid archive action.')
        suffix = f'?status={status_filter}&view={"archived" if viewing_archived else "active"}'
        return redirect('/assets/admin/borrow-requests/' + suffix)

    requests_qs = BorrowRequest.objects.select_related('member', 'asset').filter(is_archived=viewing_archived)
    if status_filter:
        requests_qs = requests_qs.filter(status=status_filter)

    paginator = Paginator(requests_qs.order_by('-date_requested'), 10)
    page_obj = paginator.get_page(request.GET.get('page'))
    for req in page_obj:
        req.can_archive = _borrow_request_can_archive(req)

    return render(
        request,
        'assets/admin_borrow_requests.html',
        {
            'borrow_requests': page_obj, 'page_obj': page_obj,
            'status_choices': [(choice.value, choice.label) for choice in BorrowStatus],
            'selected_status': status_filter, 'FeeStatus': FeeStatus, 'FeeType': FeeType,
            'viewing_archived': viewing_archived,
        }
    )


# Approve Borrow Request
@admin_required
def admin_approve_request(
    request,
    request_id
):
    borrow_request = get_object_or_404(
        BorrowRequest,
        id=request_id
    )

    if borrow_request.status != BorrowStatus.PENDING:
        messages.warning(
            request,
            "This borrow request has already been processed."
        )
        return redirect('assets:admin_borrow_requests')
    
    if request.method == 'POST':
        form = AdminBorrowApprovalForm(
        request.POST,
        instance=borrow_request
    )

        if form.is_valid():
            asset = borrow_request.asset

            # Check available quantity
            if borrow_request.quantity_requested > asset.quantity_available:
                messages.error(
                    request,
                    "Not enough units available to approve this request."
                )
                return redirect('assets:admin_borrow_requests')

            updated = form.save(commit=False)

            # Approve request
            updated.status = BorrowStatus.APPROVED
            updated.save()
            
            Activity.objects.create(
                user=borrow_request.member,
                activity_type='ASSET',
                title='Asset Borrow Request Approved',
                description=(
                    f'Your request to borrow {borrow_request.asset.name} '
                    f'({borrow_request.quantity_requested} unit(s)) was approved.'
                ),
                status='Approved',
            )
            # Create payment due for asset borrowing
            if (
                borrow_request.fee_amount > 0
                and borrow_request.fee_status == FeeStatus.PENDING
            ):
                Due.objects.get_or_create(
                    member=borrow_request.member,
                    due_type=DueType.BORROW,
                    description=(
                        f"Asset borrowing payment - "
                        f"{borrow_request.asset.name} - "
                        f"Borrow Request #{borrow_request.id}"
                        ),
                        defaults={
                            'amount': borrow_request.fee_amount,
                            'due_date': borrow_request.borrow_date,
                            'is_paid': False,
                        }
                    )

            # Inventory is deducted only when the member physically picks up the asset.
            borrow_request.inventory_deducted = False
            borrow_request.save(update_fields=['inventory_deducted'])

            messages.success(
                request,
                f"Borrow request approved for "
                f"{borrow_request.member.get_full_name() or borrow_request.member.username}."
            )

            # Notify member
            notify_user(
                borrow_request.member,
                "Borrow request approved",
                f"Your request to borrow "
                f"{borrow_request.asset.name} has been approved.",
                '/assets/my-requests/',
            )

    return redirect('assets:admin_borrow_requests')

# Reject Borrow Request
@admin_required
def admin_reject_request(
    request,
    request_id
):
    borrow_request = get_object_or_404(
        BorrowRequest,
        id=request_id,
        status=BorrowStatus.PENDING
    )

    if request.method == 'POST':
        form = AdminRemarksForm(
            request.POST,
            instance=borrow_request
        )

        if form.is_valid():
            updated = form.save(
                commit=False
            )

            updated.status = (
                BorrowStatus.REJECTED
            )
            
            updated.save()
            
            Activity.objects.create(
                user=borrow_request.member,
                activity_type='ASSET',
                title='Asset Borrow Request Rejected',
                description=(
                    f'Your request to borrow {borrow_request.asset.name} '
                    f'({borrow_request.quantity_requested} unit(s)) was rejected.'
                ),
                status='Rejected',
            )

            messages.warning(
                request,
                "Borrow request rejected."
            )
            
            notify_user(
                borrow_request.member,
                "Borrow request rejected",
                f"Your request for {borrow_request.asset.name} has been rejected.",
                '/assets/my-requests/',
            )
            return redirect('assets:admin_borrow_requests')

# Mark Picked Up
@admin_required
def admin_mark_picked_up(request, request_id):
    borrow_request = get_object_or_404(
        BorrowRequest.objects.select_related('asset', 'member'),
        id=request_id, status=BorrowStatus.APPROVED
    )
    if request.method == 'POST':
        with transaction.atomic():
            asset = Asset.objects.select_for_update().get(pk=borrow_request.asset_id)
            borrow_request = BorrowRequest.objects.select_for_update().get(pk=borrow_request.pk)
            if borrow_request.status != BorrowStatus.APPROVED:
                messages.warning(request, 'This request is no longer awaiting pickup.')
                return redirect('assets:admin_borrow_requests')
            if not borrow_request.inventory_deducted:
                if asset.status != AssetStatus.AVAILABLE:
                    messages.error(request, 'This asset is currently unavailable for pickup.')
                    return redirect('assets:admin_borrow_requests')
                if borrow_request.quantity_requested > asset.quantity_available:
                    messages.error(request, f'Only {asset.quantity_available} unit(s) are currently available. The asset cannot be marked as picked up.')
                    return redirect('assets:admin_borrow_requests')
                asset.quantity_available -= borrow_request.quantity_requested
                if asset.quantity_available == 0:
                    asset.status = AssetStatus.BORROWED
                asset.save(update_fields=['quantity_available', 'status'])
                borrow_request.inventory_deducted = True
            borrow_request.status = BorrowStatus.PICKED_UP
            borrow_request.picked_up_at = timezone.now()
            borrow_request.save(update_fields=['status', 'inventory_deducted', 'picked_up_at'])

        Activity.objects.create(
            user=borrow_request.member, activity_type='ASSET',
            title='Asset Picked Up',
            description=f'{borrow_request.asset.name} ({borrow_request.quantity_requested} unit(s)) was picked up.',
            status='Picked Up',
        )
        notify_user(borrow_request.member, 'Asset picked up',
                    f'{borrow_request.asset.name} has been marked as picked up.',
                    '/assets/my-requests/')
        messages.success(request, f"'{borrow_request.asset.name}' marked as picked up.")
    return redirect('assets:admin_borrow_requests')


# Mark Returned
@admin_required
def admin_mark_returned(
    request,
    request_id
):
    borrow_request = get_object_or_404(
        BorrowRequest,
        id=request_id,
        status=BorrowStatus.PICKED_UP
    )

    if request.method == 'POST':
        borrow_request.status = BorrowStatus.RETURNED
        borrow_request.actual_return_date = timezone.localdate()

        borrow_request.save(update_fields=['status', 'actual_return_date'])
        
        Activity.objects.create(
            user=borrow_request.member,
            activity_type='ASSET',
            title='Asset Returned',
            description=(
                f'{borrow_request.asset.name} '
                f'{borrow_request.quantity_requested} unit(s) '
                f'was successfully returned.'
            ),
            status='Returned',
        )

        asset = borrow_request.asset

        # Restore available quantity only if the returned units are not damaged
        if borrow_request.inventory_deducted and not hasattr(borrow_request, 'damage_report'):
            asset.quantity_available = min(
                asset.quantity, asset.quantity_available + borrow_request.quantity_requested
            )
        borrow_request.inventory_deducted = False
        borrow_request.save(update_fields=['inventory_deducted'])

        # Update asset status based on remaining usable quantity
        if asset.quantity_available > 0:
            asset.status = AssetStatus.AVAILABLE
        else:
            asset.status = AssetStatus.BORROWED

        asset.save()

        messages.success(
            request,
            f"'{asset.name}' marked as returned."
        )

        # Notify member
        notify_user(
            borrow_request.member,
            "Asset returned",
            f"{asset.name} has been successfully returned.",
            '/assets/my-requests/',
        )

        # Notify admins
        notify_admins(
            "Asset returned",
            f"{borrow_request.member.get_full_name() or borrow_request.member.username} "
            f"returned {asset.name}. "
            f"Quantity: {borrow_request.quantity_requested}.",
            '/assets/admin/borrow-requests/',
        )
        return redirect(
            'assets:admin_borrow_requests'
        )


# Mark Fee Paid
@admin_required
def admin_mark_fee_paid(
    request,
    request_id
):
    borrow_request = get_object_or_404(
        BorrowRequest,
        id=request_id
    )

    if request.method == 'POST':
        if (
            borrow_request.fee_status
            == FeeStatus.PENDING
        ):
            borrow_request.fee_status = (
                FeeStatus.PAID
            )

            borrow_request.save()
            
            Activity.objects.create(
                user=borrow_request.member,
                activity_type='ASSET',
                title='Asset Borrowing Fee Paid',
                description=(
                    f'Payment for borrowing {borrow_request.asset.name} '
                    f'was marked as paid.'
                ),
                status='Paid',
            )

            messages.success(
                request,
                "Fee marked as paid."
            )

            # Member Notification
            notify_user(
                borrow_request.member,
                "Borrowing fee confirmed",
                f"Payment for borrowing "
                f"{borrow_request.asset.name} "
                f"has been marked as paid.",
                '/assets/my-requests/',
            )

        else:
            messages.warning(
                request,
                "Fee status cannot be updated."
            )

    return redirect(
        'assets:admin_borrow_requests'
    )



# Refund Security Deposit
@admin_required
def admin_refund_deposit(request, request_id):
    borrow_request = get_object_or_404(
        BorrowRequest,
        id=request_id,
        fee_type=FeeType.SECURITY_DEPOSIT,
        fee_status=FeeStatus.PAID,
        status=BorrowStatus.RETURNED,
    )

    if request.method != 'POST':
        return redirect('assets:admin_borrow_requests')

    if getattr(borrow_request, 'damage_report', None) is not None:
        messages.error(
            request,
            "This deposit cannot be refunded because a damage report is filed.",
        )
        return redirect('assets:admin_borrow_requests')

    due_description = (
        f"Asset borrowing payment - "
        f"{borrow_request.asset.name} - "
        f"Borrow Request #{borrow_request.id}"
    )

    
        
    due = Due.objects.filter(
        member=borrow_request.member,
        description=due_description,
        due_type=DueType.BORROW,
    ).order_by('-id').first()

    if not due:
        messages.error(
            request,
            "No borrowing payment record exists for this request. "
            "Please verify the payment record before processing a refund.",
        )
        return redirect('assets:admin_borrow_requests')


    # Prevent duplicate refunds.
    if borrow_request.deposit_return_reference:
        messages.warning(
            request,
            "A refund has already been recorded or initiated for this deposit.",
        )
        return redirect('assets:admin_borrow_requests')

    # Identify how the original deposit was paid.
    from payments.models import Payment, PaymentStatus

    cash_payment = Payment.objects.filter(
        due=due,
        member=borrow_request.member,
        payment_method__iexact='CASH',
        status=PaymentStatus.VERIFIED,
    ).order_by('-date_reviewed', '-date_submitted').first()

    paymongo_transaction = (
        PayMongoTransaction.objects.filter(
            due=due,
            member=borrow_request.member,
            amount=borrow_request.fee_amount,
            status=PayMongoTransactionStatus.PAID,
        )
        .exclude(payment_id__isnull=True)
        .exclude(payment_id='')
        .order_by('-date_paid', '-date_created')
        .first()
    )

    # CASH PAYMENT: record a cash refund; do not call PayMongo.
    if cash_payment:
        borrow_request.deposit_return_method = 'CASH'
        borrow_request.deposit_returned_at = timezone.now()
        borrow_request.fee_status = FeeStatus.REFUNDED
        borrow_request.deposit_return_remarks = (
            f"Cash security deposit refund of "
            f"PHP {borrow_request.fee_amount:,.2f} recorded by admin."
        )
        borrow_request.deposit_return_reference = (
            f"CASH-REFUND-BR-{borrow_request.id}-"
            f"{timezone.now():%Y%m%d%H%M%S}"
        )
        borrow_request.save(
            update_fields=[
                'deposit_return_method',
                'deposit_returned_at',
                'fee_status',
                'deposit_return_remarks',
                'deposit_return_reference',
            ]
        )

        Activity.objects.create(
            user=borrow_request.member,
            activity_type='REFUND',
            title='Security Deposit Refunded',
            description=(
                f'Your security deposit of PHP '
                f'{borrow_request.fee_amount:,.2f} for '
                f'{borrow_request.asset.name} was recorded as refunded in cash.'
            ),
            status='Refunded',
        )

        notify_user(
            borrow_request.member,
            "Cash security deposit refunded",
            f"Your security deposit of PHP "
            f"{borrow_request.fee_amount:,.2f} for "
            f"{borrow_request.asset.name} has been recorded as refunded in cash.",
            '/assets/my-requests/',
        )

        messages.success(
            request,
            "Cash security deposit refund recorded successfully.",
        )
        return redirect('assets:admin_borrow_requests')

    # PAYMONGO PAYMENT: continue with the PayMongo refund flow.
    if not paymongo_transaction:
        messages.error(
            request,
            "No verified cash payment or successful PayMongo payment was found for this deposit.",
        )
        return redirect('assets:admin_borrow_requests')

    if not settings.PAYMONGO_SECRET_KEY:
        messages.error(
            request,
            "PayMongo is not configured. Please contact the administrator.",
        )
        return redirect('assets:admin_borrow_requests')

    refund_amount = int(borrow_request.fee_amount * 100)

    refund_payload = {
        "data": {
            "attributes": {
                "amount": refund_amount,
                "payment_id": paymongo_transaction.payment_id,
                "reason": "requested_by_customer",
                "notes": (
                    f"Security deposit refund for Borrow Request #{borrow_request.id}"
                ),
            }
        }
    }

    try:
        response = requests.post(
            "https://api.paymongo.com/v1/refunds",
            auth=(settings.PAYMONGO_SECRET_KEY, ""),
            json=refund_payload,
            timeout=30,
        )
        response_data = response.json()
    except requests.RequestException:
        messages.error(
            request,
            "Unable to connect to PayMongo. The deposit was not marked as refunded.",
        )
        return redirect('assets:admin_borrow_requests')
    except ValueError:
        messages.error(
            request,
            "PayMongo returned an invalid response. The deposit was not marked as refunded.",
        )
        return redirect('assets:admin_borrow_requests')

    if response.status_code >= 400:
        error_message = (
            response_data.get("errors", [{}])[0].get(
                "detail",
                "PayMongo could not create the refund.",
            )
        )
        messages.error(request, error_message)
        return redirect('assets:admin_borrow_requests')

    refund_data = response_data.get("data", {})
    refund_id = refund_data.get("id")
    refund_status = refund_data.get("attributes", {}).get("status")

    if not refund_id:
        messages.error(
            request,
            "PayMongo did not return a refund ID. The deposit was not marked as refunded.",
        )
        return redirect('assets:admin_borrow_requests')

    borrow_request.deposit_return_reference = refund_id
    borrow_request.deposit_return_method = 'PayMongo'

    if refund_status == 'succeeded':
        borrow_request.fee_status = FeeStatus.REFUNDED
        borrow_request.deposit_returned_at = timezone.now()
        borrow_request.deposit_return_remarks = (
            f"PayMongo refund completed successfully. Refund ID: {refund_id}."
        )
    else:
        borrow_request.fee_status = FeeStatus.PENDING_REFUND
        borrow_request.deposit_return_remarks = (
            f"PayMongo refund initiated. Refund ID: {refund_id}."
        )

    borrow_request.save(
        update_fields=[
            'deposit_return_reference',
            'deposit_return_method',
            'deposit_return_remarks',
            'fee_status',
            'deposit_returned_at',
        ]
    )

    if refund_status == 'succeeded':
        Activity.objects.create(
            user=borrow_request.member,
            activity_type='REFUND',
            title='Security Deposit Refunded',
            description=(
                f'Your security deposit of PHP '
                f'{borrow_request.fee_amount:,.2f} for '
                f'{borrow_request.asset.name} was successfully refunded through PayMongo.'
            ),
            status='Refunded',
        )
    else:
        Activity.objects.create(
            user=borrow_request.member,
            activity_type='REFUND',
            title='Security Deposit Refund Initiated',
            description=(
                f'A security deposit refund of PHP '
                f'{borrow_request.fee_amount:,.2f} for '
                f'{borrow_request.asset.name} was initiated through PayMongo.'
            ),
            status='Refund Initiated',
        )

    return redirect('assets:admin_borrow_requests')
