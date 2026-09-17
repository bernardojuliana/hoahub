"""
FILE: assets/views.py
WHAT IT IS: Views for the assets app
WHAT IT DOES: Handles asset listings, borrowing, approvals, returns,
              fees, deposits, and damage reports
WHY IT EXISTS: Controls the asset borrowing process for members and admins
"""

from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages

from django.core.paginator import Paginator
from django.utils import timezone

from .models import (
    Asset,
    BorrowRequest,
    DamageReport,
    AssetStatus,
    BorrowStatus,
    FeeType,
    FeeStatus
)

from .forms import (
    AssetForm,
    BorrowRequestForm,
    AdminRemarksForm,
    AdminRejectRemarksForm,
    DamageReportForm,
    DepositReturnForm
)

from accounts.models import UserRole
from payments.models import Due, DueType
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

    categories = AssetCategory.choices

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
        fee_label = 'Rental Fee'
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

            # Fee Calculation
            total_fee = (
                fee_per_unit
                * quantity_requested
            )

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


# My Borrow Requests
@login_required
def my_borrow_requests(request):
    my_requests_qs = BorrowRequest.objects.filter(
        member=request.user
    )

    paginator = Paginator(
        my_requests_qs,
        10
    )

    page_obj = paginator.get_page(
        request.GET.get('page')
    )

    for req in page_obj:
        req.payment_due = Due.objects.filter(
            member=request.user,
            due_type=DueType.OTHER,
            description=(
                f"Asset borrowing payment - "
                f"{req.asset.name} - "
                f"Borrow Request #{req.id}"
            ),
            is_paid=False,
        ).first()

    return render(
        request,
        'assets/my_borrow_requests.html',
        {
            'borrow_requests': page_obj,
            'page_obj': page_obj,
        }
    )

# Damage Report
@login_required
def damage_report_submit(
    request,
    borrow_request_id
):
    borrow_request = get_object_or_404(
        BorrowRequest,
        id=borrow_request_id,
        member=request.user,
        status=BorrowStatus.APPROVED
    )

    # Existing Damage Report
    if hasattr(
        borrow_request,
        'damage_report'
    ):
        messages.warning(
            request,
            "A damage report has already been filed for this request."
        )
        return redirect(
            'assets:my_borrow_requests'
        )

    if request.method == 'POST':
        form = DamageReportForm(
            request.POST,
            request.FILES
        )

        if form.is_valid():
            damage_report = form.save(
                commit=False
            )

            damage_report.borrow_request = (
                borrow_request
            )

            damage_report.save()

            asset = borrow_request.asset
            asset.status = AssetStatus.DAMAGED
            asset.save()

            messages.success(
                request,
                "Damage report submitted. "
                "The admin has been notified."
            )

            # Admin Notification
            notify_admins(
                "Asset damage reported",
                f"{request.user.get_full_name() or request.user.username} "
                f"reported damage for {asset.name}.",
                '/assets/admin/borrow-requests/',
            )

            return redirect(
                'assets:my_borrow_requests'
            )

    else:
        form = DamageReportForm()

    return render(
        request,
        'assets/damage_report_form.html',
        {
            'form': form,
            'borrow_request': borrow_request,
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
    status_filter = request.GET.get(
        'status',
        ''
    )

    requests = BorrowRequest.objects.select_related(
        'member',
        'asset'
    )

    if status_filter:
        requests = requests.filter(
            status=status_filter
        )

    paginator = Paginator(
        requests,
        10
    )

    page_obj = paginator.get_page(
        request.GET.get('page')
    )

    return render(
        request,
        'assets/admin_borrow_requests.html',
        {
            'borrow_requests': page_obj,
            'page_obj': page_obj,
            'status_choices': BorrowStatus.choices,
            'selected_status': status_filter,
            'FeeStatus': FeeStatus,
            'FeeType': FeeType,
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
        id=request_id,
        status=BorrowStatus.PENDING
    )

    if request.method == 'POST':
        form = AdminRemarksForm(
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
            # Create payment due for asset borrowing
            if (
                borrow_request.fee_amount > 0
                and borrow_request.fee_status == FeeStatus.PENDING
            ):
                Due.objects.get_or_create(
                    member=borrow_request.member,
                    due_type=DueType.OTHER,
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

            # Reduce available quantity
            asset.quantity_available -= borrow_request.quantity_requested

            if asset.quantity_available == 0:
                asset.status = AssetStatus.BORROWED

            asset.save()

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

            messages.warning(
                request,
                "Borrow request rejected."
            )

            # Member Notification
            notify_user(
                borrow_request.member,
                "Borrow request rejected",
                updated.admin_remarks
                or
                f"Your request to borrow "
                f"{borrow_request.asset.name} was rejected.",
                '/assets/my-requests/',
            )

    return redirect(
        'assets:admin_borrow_requests'
    )


# Mark Returned
@admin_required
def admin_mark_returned(
    request,
    request_id
):
    borrow_request = get_object_or_404(
        BorrowRequest,
        id=request_id,
        status=BorrowStatus.APPROVED
    )

    if request.method == 'POST':
        borrow_request.status = (
            BorrowStatus.RETURNED
        )

        borrow_request.save()

        asset = borrow_request.asset

        # Restore Available Quantity
        asset.quantity_available += (
            borrow_request.quantity_requested
        )

        # Restore Asset Status
        if asset.status != AssetStatus.DAMAGED:
            if (
                asset.quantity_available
                >= asset.quantity
            ):
                asset.status = (
                    AssetStatus.AVAILABLE
                )

        asset.save()

        messages.success(
            request,
            f"'{asset.name}' marked as returned."
        )

        # Member Notification
        notify_user(
            borrow_request.member,
            "Asset marked returned",
            f"{asset.name} has been marked as returned.",
            '/assets/my-requests/',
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
def admin_refund_deposit(
    request,
    request_id
):
    borrow_request = get_object_or_404(
        BorrowRequest,
        id=request_id,
        fee_type=FeeType.SECURITY_DEPOSIT,
        fee_status=FeeStatus.PAID,
        status=BorrowStatus.RETURNED
    )

    if request.method == 'POST':

        # Damage Report Check
        if hasattr(
            borrow_request,
            'damage_report'
        ):
            messages.error(
                request,
                "This deposit cannot be returned "
                "while a damage report is filed."
            )

            return redirect(
                'assets:admin_borrow_requests'
            )

        form = DepositReturnForm(
            request.POST,
            request.FILES,
            instance=borrow_request
        )

        if form.is_valid():
            returned_request = form.save(
                commit=False
            )

            returned_request.fee_status = (
                FeeStatus.RETURNED
            )

            returned_request.deposit_returned_at = (
                timezone.now()
            )

            returned_request.save()

            messages.success(
                request,
                "Security deposit return details saved."
            )

            # Member Notification
            notify_user(
                borrow_request.member,
                "Security deposit returned",
                f"Your deposit for "
                f"{borrow_request.asset.name} "
                f"was returned via "
                f"{returned_request.deposit_return_method}.",
                '/assets/my-requests/',
            )

        else:
            messages.error(
                request,
                "Please provide a return method "
                "and valid proof file."
            )

    return redirect(
        'assets:admin_borrow_requests'
    )