"""
FILE: assets/views.py
WHAT IT IS: View functions for the assets app
WHAT IT DOES: Handles asset inventory management, borrow requests, and damage reports
WHY IT EXISTS: Each URL needs a view to process the request and return a response.

Views defined here:
  --- Member views ---
  asset_list            → browse available assets
  borrow_request_submit → submit a borrow request for an asset
  my_borrow_requests    → view your own borrow request history
  damage_report_submit  → file a damage report on a returned asset

  --- Admin views ---
  admin_asset_list      → full asset inventory with add/edit/delete
  admin_asset_add       → add a new asset
  admin_asset_edit      → edit an existing asset
  admin_asset_delete    → delete an asset
  admin_borrow_requests → list all pending borrow requests
  admin_approve_request → approve a borrow request
  admin_reject_request  → reject a borrow request
  admin_mark_returned   → mark an asset as returned
"""

from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.core.paginator import Paginator

from .models import Asset, BorrowRequest, DamageReport, AssetStatus, BorrowStatus
from .forms import AssetForm, BorrowRequestForm, AdminRemarksForm, DamageReportForm
from accounts.models import UserRole


# --- SECTION: Helper — Admin Access Check ---
# Purpose: Block non-admins from admin-only asset management pages.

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

# --- SECTION: Member — Asset List ---
# Purpose: Show members a list of available assets they can borrow.

@login_required
def asset_list(request):
    """
    Shows all assets to members. They can filter by category.
    Only shows assets that are available to borrow.
    """
    # Get the category filter from the URL query string
    # Example: /assets/?category=FURNITURE
    category_filter = request.GET.get('category', '')

    # Start with all assets
    assets = Asset.objects.all()

    # Apply category filter if provided
    if category_filter:
        assets = assets.filter(category=category_filter)

    # Get all category choices to populate the filter dropdown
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


# --- SECTION: Member — Submit Borrow Request ---
# Purpose: Member submits a request to borrow a specific asset.

@login_required
def borrow_request_submit(request, asset_id):
    """
    Shows the borrow request form for a specific asset and handles submission.

    GET  → Show the form
    POST → Validate and save the borrow request

    NOTE: We check if the asset is available before allowing a request.
    """
    asset = get_object_or_404(Asset, id=asset_id)

    # Don't allow requests for unavailable assets
    if not asset.is_available():
        messages.warning(request, f"'{asset.name}' is currently not available for borrowing.")
        return redirect('assets:asset_list')

    if request.method == 'POST':
        form = BorrowRequestForm(request.POST)

        if form.is_valid():
            # Check requested quantity doesn't exceed available
            quantity_requested = form.cleaned_data['quantity_requested']
            if quantity_requested > asset.quantity_available:
                messages.error(
                    request,
                    f"Only {asset.quantity_available} unit(s) available. "
                    f"You requested {quantity_requested}."
                )
                return render(request, 'assets/borrow_request_form.html', {
                    'form': form,
                    'asset': asset,
                })

            # Save the borrow request (don't commit yet — set member and asset first)
            borrow_request = form.save(commit=False)
            borrow_request.member = request.user
            borrow_request.asset = asset
            borrow_request.status = BorrowStatus.PENDING
            borrow_request.save()

            messages.success(
                request,
                f"Your borrow request for '{asset.name}' has been submitted. "
                f"Please wait for admin approval."
            )
            return redirect('assets:my_borrow_requests')

    else:
        form = BorrowRequestForm()

    return render(request, 'assets/borrow_request_form.html', {
        'form': form,
        'asset': asset,
    })


# --- SECTION: Member — My Borrow Requests ---
# Purpose: Member views their own borrow request history.

@login_required
def my_borrow_requests(request):
    """
    Shows the logged-in member's own borrow requests and their statuses.
    IMPORTANT: Members can only see their OWN requests — not other members'.
    """
    # Filter by the currently logged-in user only
    my_requests_qs = BorrowRequest.objects.filter(member=request.user)
    paginator = Paginator(my_requests_qs, 10)
    page_obj  = paginator.get_page(request.GET.get('page'))

    return render(request, 'assets/my_borrow_requests.html', {
        'borrow_requests': page_obj,
        'page_obj':        page_obj,
    })


# --- SECTION: Member — Submit Damage Report ---
# Purpose: Member files a damage report when returning a damaged asset.

@login_required
def damage_report_submit(request, borrow_request_id):
    """
    Member files a damage report for one of their approved borrow requests.
    Only the member who owns the borrow request can file a report.
    """
    borrow_request = get_object_or_404(
        BorrowRequest,
        id=borrow_request_id,
        member=request.user,         # IMPORTANT: ensures member owns this request
        status=BorrowStatus.APPROVED  # Can only report damage on approved requests
    )

    # Don't allow filing a second damage report for the same borrow request
    if hasattr(borrow_request, 'damage_report'):
        messages.warning(request, "A damage report has already been filed for this request.")
        return redirect('assets:my_borrow_requests')

    if request.method == 'POST':
        form = DamageReportForm(request.POST, request.FILES)

        if form.is_valid():
            damage_report = form.save(commit=False)
            damage_report.borrow_request = borrow_request
            damage_report.save()

            # Update the asset status to DAMAGED
            asset = borrow_request.asset
            asset.status = AssetStatus.DAMAGED
            asset.save()

            messages.success(request, "Damage report submitted. The admin has been notified.")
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

# --- SECTION: Admin — Asset Inventory List ---
# Purpose: Admin sees all assets with options to add, edit, or delete.

@admin_required
def admin_asset_list(request):
    """Full asset inventory — admin only."""
    assets_qs = Asset.objects.all()
    paginator = Paginator(assets_qs, 10)
    page_obj  = paginator.get_page(request.GET.get('page'))

    return render(request, 'assets/admin_asset_list.html', {
        'assets':   page_obj,
        'page_obj': page_obj,
    })


# --- SECTION: Admin — Add Asset ---

@admin_required
def admin_asset_add(request):
    """Admin adds a new asset to the inventory."""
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


# --- SECTION: Admin — Edit Asset ---

@admin_required
def admin_asset_edit(request, asset_id):
    """Admin edits an existing asset."""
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


# --- SECTION: Admin — Delete Asset ---

@admin_required
def admin_asset_delete(request, asset_id):
    """Admin deletes an asset from the inventory."""
    asset = get_object_or_404(Asset, id=asset_id)

    if request.method == 'POST':
        asset_name = asset.name
        asset.delete()
        messages.success(request, f"'{asset_name}' has been removed from the inventory.")
        return redirect('assets:admin_asset_list')

    return redirect('assets:admin_asset_list')


# --- SECTION: Admin — All Borrow Requests ---
# Purpose: Admin sees all borrow requests across all members.

@admin_required
def admin_borrow_requests(request):
    """Admin views all borrow requests, filterable by status."""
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
    })


# --- SECTION: Admin — Approve Borrow Request ---

@admin_required
def admin_approve_request(request, request_id):
    """
    Admin approves a borrow request.
    Decreases the asset's available quantity.
    """
    borrow_request = get_object_or_404(BorrowRequest, id=request_id, status=BorrowStatus.PENDING)

    if request.method == 'POST':
        form = AdminRemarksForm(request.POST, instance=borrow_request)
        if form.is_valid():
            # Check there are still enough units available
            asset = borrow_request.asset
            if borrow_request.quantity_requested > asset.quantity_available:
                messages.error(request, "Not enough units available to approve this request.")
                return redirect('assets:admin_borrow_requests')

            updated = form.save(commit=False)
            updated.status = BorrowStatus.APPROVED
            updated.save()

            # Reduce available quantity
            asset.quantity_available -= borrow_request.quantity_requested
            if asset.quantity_available == 0:
                asset.status = AssetStatus.BORROWED
            asset.save()

            messages.success(
                request,
                f"Borrow request approved for {borrow_request.member.get_full_name() or borrow_request.member.username}."
            )

    return redirect('assets:admin_borrow_requests')


# --- SECTION: Admin — Reject Borrow Request ---

@admin_required
def admin_reject_request(request, request_id):
    """Admin rejects a borrow request."""
    borrow_request = get_object_or_404(BorrowRequest, id=request_id, status=BorrowStatus.PENDING)

    if request.method == 'POST':
        form = AdminRemarksForm(request.POST, instance=borrow_request)
        if form.is_valid():
            updated = form.save(commit=False)
            updated.status = BorrowStatus.REJECTED
            updated.save()
            messages.warning(request, "Borrow request rejected.")

    return redirect('assets:admin_borrow_requests')


# --- SECTION: Admin — Mark Asset as Returned ---

@admin_required
def admin_mark_returned(request, request_id):
    """
    Admin marks a borrowed asset as returned.
    Increases the asset's available quantity back.
    """
    borrow_request = get_object_or_404(BorrowRequest, id=request_id, status=BorrowStatus.APPROVED)

    if request.method == 'POST':
        borrow_request.status = BorrowStatus.RETURNED
        borrow_request.save()

        # Restore the available quantity
        asset = borrow_request.asset
        asset.quantity_available += borrow_request.quantity_requested

        # Only set back to AVAILABLE if not damaged
        if asset.status != AssetStatus.DAMAGED:
            if asset.quantity_available >= asset.quantity:
                asset.status = AssetStatus.AVAILABLE
        asset.save()

        messages.success(request, f"'{asset.name}' marked as returned.")

    return redirect('assets:admin_borrow_requests')
