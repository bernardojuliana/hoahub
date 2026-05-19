from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.core.paginator import Paginator
from django.utils import timezone

from .models import Asset, BorrowRequest, DamageReport, AssetStatus, BorrowStatus, FeeType, FeeStatus
from .forms import AssetForm, BorrowRequestForm, AdminRemarksForm, AdminRejectRemarksForm, DamageReportForm, DepositReturnForm
from accounts.models import UserRole
from community.services import notify_admins, notify_user


def admin_required(view_func):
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

@login_required
def asset_list(request):
    category_filter = request.GET.get('category', '')
    assets = Asset.objects.all()
    if category_filter:
        assets = assets.filter(category=category_filter)

    from .models import AssetCategory
    categories = AssetCategory.choices

    paginator = Paginator(assets, 10)
    page_obj  = paginator.get_page(request.GET.get('page'))

    return render(request, 'assets/asset_list.html', {
        'assets':            page_obj,
        'page_obj':          page_obj,
        'categories':        categories,
        'selected_category': category_filter,
    })


@login_required
def borrow_request_submit(request, asset_id):
    asset = get_object_or_404(Asset, id=asset_id)

    if not asset.is_available():
        messages.warning(request, f"'{asset.name}' is currently not available for borrowing.")
        return redirect('assets:asset_list')

    # Determine fee type and per-unit amount based on user role
    user_is_homeowner = request.user.role == UserRole.HOMEOWNER
    if user_is_homeowner:
        fee_label     = 'Security Deposit'
        fee_per_unit  = asset.security_deposit
        computed_type = FeeType.SECURITY_DEPOSIT
    else:
        fee_label     = 'Rental Fee'
        fee_per_unit  = asset.rental_fee
        computed_type = FeeType.RENTAL_FEE

    if request.method == 'POST':
        form = BorrowRequestForm(request.POST)

        if form.is_valid():
            quantity_requested = form.cleaned_data['quantity_requested']
            if quantity_requested > asset.quantity_available:
                messages.error(
                    request,
                    f"Only {asset.quantity_available} unit(s) available. "
                    f"You requested {quantity_requested}."
                )
                return render(request, 'assets/borrow_request_form.html', {
                    'form':              form,
                    'asset':             asset,
                    'fee_label':         fee_label,
                    'fee_per_unit':      fee_per_unit,
                    'user_is_homeowner': user_is_homeowner,
                })

            total_fee = fee_per_unit * quantity_requested

            borrow_request = form.save(commit=False)
            borrow_request.member = request.user
            borrow_request.asset  = asset
            borrow_request.status = BorrowStatus.PENDING

            if total_fee > 0:
                borrow_request.fee_type   = computed_type
                borrow_request.fee_amount = total_fee
                borrow_request.fee_status = FeeStatus.PENDING
            else:
                borrow_request.fee_type   = ''
                borrow_request.fee_amount = 0
                borrow_request.fee_status = FeeStatus.NOT_APPLICABLE

            borrow_request.save()

            messages.success(
                request,
                f"Your borrow request for '{asset.name}' has been submitted. "
                f"Please wait for admin approval."
            )
            notify_admins(
                "New asset borrow request",
                f"{request.user.get_full_name() or request.user.username} requested {asset.name}.",
                '/assets/admin/borrow-requests/',
            )
            return redirect('assets:my_borrow_requests')

    else:
        form = BorrowRequestForm()

    return render(request, 'assets/borrow_request_form.html', {
        'form':              form,
        'asset':             asset,
        'fee_label':         fee_label,
        'fee_per_unit':      fee_per_unit,
        'user_is_homeowner': user_is_homeowner,
    })


@login_required
def my_borrow_requests(request):
    my_requests_qs = BorrowRequest.objects.filter(member=request.user)
    paginator = Paginator(my_requests_qs, 10)
    page_obj  = paginator.get_page(request.GET.get('page'))

    return render(request, 'assets/my_borrow_requests.html', {
        'borrow_requests': page_obj,
        'page_obj':        page_obj,
    })


@login_required
def damage_report_submit(request, borrow_request_id):
    borrow_request = get_object_or_404(
        BorrowRequest,
        id=borrow_request_id,
        member=request.user,
        status=BorrowStatus.APPROVED
    )

    if hasattr(borrow_request, 'damage_report'):
        messages.warning(request, "A damage report has already been filed for this request.")
        return redirect('assets:my_borrow_requests')

    if request.method == 'POST':
        form = DamageReportForm(request.POST, request.FILES)

        if form.is_valid():
            damage_report = form.save(commit=False)
            damage_report.borrow_request = borrow_request
            damage_report.save()

            asset = borrow_request.asset
            asset.status = AssetStatus.DAMAGED
            asset.save()

            messages.success(request, "Damage report submitted. The admin has been notified.")
            notify_admins(
                "Asset damage reported",
                f"{request.user.get_full_name() or request.user.username} reported damage for {asset.name}.",
                '/assets/admin/borrow-requests/',
            )
            return redirect('assets:my_borrow_requests')

    else:
        form = DamageReportForm()

    return render(request, 'assets/damage_report_form.html', {
        'form': form,
        'borrow_request': borrow_request,
    })


# ============================================================
# ADMIN VIEWS
# ============================================================

@admin_required
def admin_asset_list(request):
    assets_qs = Asset.objects.all()
    paginator = Paginator(assets_qs, 10)
    page_obj  = paginator.get_page(request.GET.get('page'))

    return render(request, 'assets/admin_asset_list.html', {
        'assets':   page_obj,
        'page_obj': page_obj,
    })


@admin_required
def admin_asset_add(request):
    if request.method == 'POST':
        form = AssetForm(request.POST, request.FILES)
        if form.is_valid():
            form.save()
            messages.success(request, "Asset added successfully.")
            return redirect('assets:admin_asset_list')
    else:
        form = AssetForm()

    return render(request, 'assets/admin_asset_form.html', {
        'form': form,
        'form_title': 'Add New Asset',
    })


@admin_required
def admin_asset_edit(request, asset_id):
    asset = get_object_or_404(Asset, id=asset_id)

    if request.method == 'POST':
        form = AssetForm(request.POST, request.FILES, instance=asset)
        if form.is_valid():
            form.save()
            messages.success(request, f"'{asset.name}' updated successfully.")
            return redirect('assets:admin_asset_list')
    else:
        form = AssetForm(instance=asset)

    return render(request, 'assets/admin_asset_form.html', {
        'form': form,
        'form_title': f'Edit Asset: {asset.name}',
        'asset': asset,
    })


@admin_required
def admin_asset_delete(request, asset_id):
    asset = get_object_or_404(Asset, id=asset_id)

    if request.method == 'POST':
        asset_name = asset.name
        asset.delete()
        messages.success(request, f"'{asset_name}' has been removed from the inventory.")
        return redirect('assets:admin_asset_list')

    return redirect('assets:admin_asset_list')


@admin_required
def admin_borrow_requests(request):
    status_filter = request.GET.get('status', '')
    requests = BorrowRequest.objects.select_related('member', 'asset')

    if status_filter:
        requests = requests.filter(status=status_filter)

    paginator = Paginator(requests, 10)
    page_obj  = paginator.get_page(request.GET.get('page'))

    return render(request, 'assets/admin_borrow_requests.html', {
        'borrow_requests': page_obj,
        'page_obj':        page_obj,
        'status_choices':  BorrowStatus.choices,
        'selected_status': status_filter,
        'FeeStatus':       FeeStatus,
        'FeeType':         FeeType,
    })


@admin_required
def admin_approve_request(request, request_id):
    borrow_request = get_object_or_404(BorrowRequest, id=request_id, status=BorrowStatus.PENDING)

    if request.method == 'POST':
        form = AdminRejectRemarksForm(request.POST, instance=borrow_request)
        if form.is_valid():
            asset = borrow_request.asset
            if borrow_request.quantity_requested > asset.quantity_available:
                messages.error(request, "Not enough units available to approve this request.")
                return redirect('assets:admin_borrow_requests')

            updated = form.save(commit=False)
            updated.status = BorrowStatus.APPROVED
            updated.save()

            asset.quantity_available -= borrow_request.quantity_requested
            if asset.quantity_available == 0:
                asset.status = AssetStatus.BORROWED
            asset.save()

            messages.success(
                request,
                f"Borrow request approved for {borrow_request.member.get_full_name() or borrow_request.member.username}."
            )
            notify_user(
                borrow_request.member,
                "Borrow request approved",
                f"Your request to borrow {borrow_request.asset.name} has been approved.",
                '/assets/my-requests/',
            )

    return redirect('assets:admin_borrow_requests')


@admin_required
def admin_reject_request(request, request_id):
    borrow_request = get_object_or_404(BorrowRequest, id=request_id, status=BorrowStatus.PENDING)

    if request.method == 'POST':
        form = AdminRemarksForm(request.POST, instance=borrow_request)
        if form.is_valid():
            updated = form.save(commit=False)
            updated.status = BorrowStatus.REJECTED
            updated.save()
            messages.warning(request, "Borrow request rejected.")
            notify_user(
                borrow_request.member,
                "Borrow request rejected",
                updated.admin_remarks or f"Your request to borrow {borrow_request.asset.name} was rejected.",
                '/assets/my-requests/',
            )

    return redirect('assets:admin_borrow_requests')


@admin_required
def admin_mark_returned(request, request_id):
    borrow_request = get_object_or_404(BorrowRequest, id=request_id, status=BorrowStatus.APPROVED)

    if request.method == 'POST':
        borrow_request.status = BorrowStatus.RETURNED
        borrow_request.save()

        asset = borrow_request.asset
        asset.quantity_available += borrow_request.quantity_requested

        if asset.status != AssetStatus.DAMAGED:
            if asset.quantity_available >= asset.quantity:
                asset.status = AssetStatus.AVAILABLE
        asset.save()

        messages.success(request, f"'{asset.name}' marked as returned.")
        notify_user(
            borrow_request.member,
            "Asset marked returned",
            f"{asset.name} has been marked as returned.",
            '/assets/my-requests/',
        )

    return redirect('assets:admin_borrow_requests')


@admin_required
def admin_mark_fee_paid(request, request_id):
    """Admin confirms that the member has paid their rental fee or security deposit."""
    borrow_request = get_object_or_404(BorrowRequest, id=request_id)

    if request.method == 'POST':
        if borrow_request.fee_status == FeeStatus.PENDING:
            borrow_request.fee_status = FeeStatus.PAID
            borrow_request.save()
            messages.success(request, "Fee marked as paid.")
            notify_user(
                borrow_request.member,
                "Borrowing fee confirmed",
                f"Payment for borrowing {borrow_request.asset.name} has been marked as paid.",
                '/assets/my-requests/',
            )
        else:
            messages.warning(request, "Fee status cannot be updated.")

    return redirect('assets:admin_borrow_requests')


@admin_required
def admin_refund_deposit(request, request_id):
    """Admin marks a security deposit as refunded after asset is returned."""
    borrow_request = get_object_or_404(
        BorrowRequest, id=request_id,
        fee_type=FeeType.SECURITY_DEPOSIT,
        fee_status=FeeStatus.PAID,
        status=BorrowStatus.RETURNED
    )

    if request.method == 'POST':
        if hasattr(borrow_request, 'damage_report'):
            messages.error(request, "This deposit cannot be returned while a damage report is filed.")
            return redirect('assets:admin_borrow_requests')

        form = DepositReturnForm(request.POST, request.FILES, instance=borrow_request)
        if form.is_valid():
            returned_request = form.save(commit=False)
            returned_request.fee_status = FeeStatus.RETURNED
            returned_request.deposit_returned_at = timezone.now()
            returned_request.save()
            messages.success(request, "Security deposit return details saved.")
            notify_user(
                borrow_request.member,
                "Security deposit returned",
                f"Your deposit for {borrow_request.asset.name} was returned via {returned_request.deposit_return_method}.",
                '/assets/my-requests/',
            )
        else:
            messages.error(request, "Please provide a return method and valid proof file.")

    return redirect('assets:admin_borrow_requests')
