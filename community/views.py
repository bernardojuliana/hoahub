"""
FILE: community/views.py
WHAT IT IS: View functions for the community app
WHAT IT DOES: Handles announcements, complaints/requests, and donation logs
WHY IT EXISTS: Each URL needs a view to process the request and return a response.

Views defined here:
  --- Shared/Member views ---
  announcements_list     → all published announcements (members) / all (admin)
  announcement_detail    → view a single announcement
  complaint_submit       → member submits a complaint or request
  my_complaints          → member tracks their own complaint submissions
  donations_list         → public donation log visible to all members

  --- Admin views ---
  admin_announcement_create → create a new announcement
  admin_announcement_edit   → edit an announcement
  admin_announcement_delete → delete an announcement
  admin_complaints_list     → all complaints with status filter
  admin_complaint_update    → admin updates status and adds notes
  admin_donation_log        → admin views and logs donations
  admin_donation_create     → admin creates a donation record
  admin_donation_delete     → admin deletes a donation record
"""

from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.core.paginator import Paginator

from .models import (
    Announcement, AnnouncementStatus,
    Complaint, ComplaintStatus,
    Donation, Notification
)
from .forms import AnnouncementForm, ComplaintForm, ComplaintUpdateForm, DonationForm
from accounts.models import UserRole
from activity.models import Activity
from payments.models import Due
from django.contrib.auth import get_user_model

User = get_user_model()


# ============================================================
# ADMIN PAYMENT NOTIFICATION SYNC
# ============================================================

def sync_missing_admin_payment_notifications():
    """
    Backfill admin notifications for dues that are already marked
    Paid in Dues Management but do not yet have a Payment received
    notification.

    Includes monthly dues and other paid dues as well as amenity dues.
    IMPORTANT:
    Due has date_created, not updated_at. Do not order by updated_at.
    """
    paid_dues = (
        Due.objects
        .filter(
            is_paid=True,
        )
        .select_related("member")
        .order_by("-date_created", "-id")
    )

    admin_users = User.objects.filter(role=UserRole.ADMIN)

    for due in paid_dues:
        member_name = (
            due.member.get_full_name()
            or due.member.username
        )

        title = "Payment received"
        message = (
            f"{member_name} successfully paid "
            f"₱{due.amount:,.2f} via PayMongo."
        )

        # Notification has no Due foreign key, so use the exact
        # recipient/title/message combination to keep this idempotent.
        for admin in admin_users:
            if not Notification.objects.filter(
                recipient=admin,
                title=title,
                message=message,
            ).exists():
                Notification.objects.create(
                    recipient=admin,
                    title=title,
                    message=message,
                    url="/payments/admin/dues/",
                    is_read=False,
                )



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
# ANNOUNCEMENTS
# ============================================================

# --- SECTION: Announcements List ---
# Members see only PUBLISHED. Admins see all (draft + published).

@login_required
def announcements_list(request):
    """
    Shows announcements to all logged-in users.
    - Members only see PUBLISHED announcements.
    - Admins see all announcements including drafts.
    """
    if request.user.role == UserRole.ADMIN:
        announcements_qs = Announcement.objects.all()
    else:
        announcements_qs = Announcement.objects.filter(status=AnnouncementStatus.PUBLISHED)

    paginator = Paginator(announcements_qs, 10)
    page_obj  = paginator.get_page(request.GET.get('page'))

    return render(request, 'community/announcements_list.html', {
        'announcements': page_obj,
        'page_obj':      page_obj,
    })


# --- SECTION: Announcement Detail ---

@login_required
def announcement_detail(request, announcement_id):
    """
    Shows the full content of a single announcement.
    Members can only view PUBLISHED announcements.
    """
    if request.user.role == UserRole.ADMIN:
        announcement = get_object_or_404(Announcement, id=announcement_id)
    else:
        # IMPORTANT: Members cannot view draft announcements
        announcement = get_object_or_404(
            Announcement,
            id=announcement_id,
            status=AnnouncementStatus.PUBLISHED
        )

    return render(request, 'community/announcement_detail.html', {
        'announcement': announcement,
    })


# --- SECTION: Admin — Create Announcement ---

@admin_required
def admin_announcement_create(request):
    """Admin creates a new announcement (saved as Draft or Published)."""
    if request.method == 'POST':
        form = AnnouncementForm(request.POST)
        if form.is_valid():
            announcement = form.save(commit=False)
            announcement.posted_by = request.user
            announcement.save()
            messages.success(request, f"Announcement '{announcement.title}' saved.")
            return redirect('community:announcements_list')

        # The create form is submitted from the announcements-list modal.
        # Return to that list instead of sending the admin to the old standalone form.
        messages.error(request, "The announcement could not be saved. Please check the required fields and try again.")
        return redirect('community:announcements_list')

    # Keep the standalone form route working for existing links/bookmarks.
    form = AnnouncementForm()
    return render(request, 'community/admin_announcement_form.html', {
        'form':       form,
        'form_title': 'Create Announcement',
    })


# --- SECTION: Admin — Edit Announcement ---

@admin_required
def admin_announcement_edit(request, announcement_id):
    """Admin edits an existing announcement."""
    announcement = get_object_or_404(Announcement, id=announcement_id)

    if request.method == 'POST':
        form = AnnouncementForm(request.POST, instance=announcement)
        if form.is_valid():
            form.save()
            messages.success(request, "Announcement updated.")
            return redirect('community:announcements_list')

        # The update form is submitted from the announcement's edit modal.
        # Keep the admin on the list page if server-side validation fails.
        messages.error(request, "The announcement could not be updated. Please check the required fields and try again.")
        return redirect('community:announcements_list')

    # Keep the standalone edit route working for existing links/bookmarks.
    form = AnnouncementForm(instance=announcement)
    return render(request, 'community/admin_announcement_form.html', {
        'form':         form,
        'form_title':   f'Edit: {announcement.title}',
        'announcement': announcement,
    })


# --- SECTION: Admin — Delete Announcement ---

@admin_required
def admin_announcement_delete(request, announcement_id):
    """Admin deletes an announcement."""
    announcement = get_object_or_404(Announcement, id=announcement_id)
    if request.method == 'POST':
        title = announcement.title
        announcement.delete()
        messages.success(request, f"'{title}' has been deleted.")
    return redirect('community:announcements_list')


# ============================================================
# COMPLAINTS & REQUESTS
# ============================================================

# --- SECTION: Member — Submit Complaint ---

@login_required
def complaint_submit(request):
    """Member submits a complaint from the standalone page or My Complaints modal."""
    from_modal = request.method == 'POST' and request.POST.get('from_modal') == '1'

    if request.method == 'POST':
        form = ComplaintForm(request.POST)
        if form.is_valid():
            complaint = form.save(commit=False)
            complaint.submitted_by = request.user
            complaint.status = ComplaintStatus.RECEIVED
            complaint.save()

            # Notify every admin that a new complaint/request was submitted.
            admin_users = User.objects.filter(role=UserRole.ADMIN)
            for admin in admin_users:
                Notification.objects.create(
                    recipient=admin,
                    title='New Complaint/Request',
                    message=(
                        f'{request.user.get_full_name() or request.user.username} '
                        f'submitted a new complaint/request: "{complaint.subject}".'
                    ),
                    url=reverse('community:admin_complaints_list'),
                    is_read=False,
                )

            Activity.objects.create(
                user=request.user,
                activity_type='COMPLAINT',
                title='Complaint/Request Submitted',
                description='Your complaint/request has been successfully submitted.',
                status='Received',
            )
            messages.success(
                request,
                "Your complaint/request has been submitted. "
                "You can track its status on this page."
            )
            return redirect('community:my_complaints')
    else:
        form = ComplaintForm()

    # For modal submissions with validation errors, return to My Complaints
    # and pass the bound form so the modal can reopen and display errors.
    if from_modal:
        complaints_qs = Complaint.objects.filter(submitted_by=request.user)
        paginator = Paginator(complaints_qs, 10)
        page_obj = paginator.get_page(request.GET.get('page'))
        return render(request, 'community/my_complaints.html', {
            'complaints': page_obj,
            'page_obj': page_obj,
            'form': form,
        })

    return render(request, 'community/complaint_form.html', {'form': form})


# --- SECTION: Member — My Complaints ---
# IMPORTANT: Members only see their OWN complaints.

@login_required
def my_complaints(request):
    """Shows the member's complaints and supplies a blank form for the modal."""
    complaints_qs = Complaint.objects.filter(submitted_by=request.user)
    paginator = Paginator(complaints_qs, 10)
    page_obj = paginator.get_page(request.GET.get('page'))

    return render(request, 'community/my_complaints.html', {
        'complaints': page_obj,
        'page_obj': page_obj,
        'form': ComplaintForm(),
    })


# --- SECTION: Admin — All Complaints ---

@admin_required
def admin_complaints_list(request):
    """Admin sees all complaints across all members, filterable by status."""
    status_filter = request.GET.get('status', '')
    complaints_qs = Complaint.objects.select_related('submitted_by')

    if status_filter:
        complaints_qs = complaints_qs.filter(status=status_filter)

    paginator = Paginator(complaints_qs, 10)
    page_obj  = paginator.get_page(request.GET.get('page'))

    status_choices = [(choice.value, choice.label) for choice in ComplaintStatus]

    return render(request, 'community/admin_complaints_list.html', {
        'complaints':     page_obj,
        'page_obj':       page_obj,
        'status_choices': status_choices,
        'status_filter':  status_filter,
    })


# --- SECTION: Admin — Update Complaint Status ---

@admin_required
def admin_complaint_update(request, complaint_id):
    """Admin updates the status and adds notes to a complaint."""
    complaint = get_object_or_404(Complaint, id=complaint_id)

    if request.method == 'POST':
        previous_status = complaint.status
        previous_notes = complaint.admin_notes
        form = ComplaintUpdateForm(request.POST, instance=complaint)
        if form.is_valid():
            updated_complaint = form.save()

            # Notify the member only when the status or admin notes actually change.
            status_changed = previous_status != updated_complaint.status
            notes_changed = previous_notes != updated_complaint.admin_notes
            if status_changed or notes_changed:
                notification_message = (
                    f'Your complaint/request "{updated_complaint.subject}" was updated. '
                    f'Current status: {updated_complaint.get_status_display()}.'
                )
                if updated_complaint.admin_notes:
                    notification_message += (
                        f' Admin notes: {updated_complaint.admin_notes}'
                    )

                Notification.objects.create(
                    recipient=updated_complaint.submitted_by,
                    title='Complaint/Request Updated',
                    message=notification_message,
                    url=reverse('community:my_complaints'),
                    is_read=False,
                )

            Activity.objects.create(
                user=complaint.submitted_by,
                activity_type='COMPLAINT',
                title='Complaint/Request Status Updated',
                description=(
                    f'Your complaint/request status was updated to '
                    f'{updated_complaint.get_status_display()}.'
                ),
                status=updated_complaint.get_status_display(),
            )

            messages.success(request, "Complaint status updated.")
            return redirect('community:admin_complaints_list')
    else:
        form = ComplaintUpdateForm(instance=complaint)

    return render(request, 'community/admin_complaint_update.html', {
        'form':      form,
        'complaint': complaint,
    })


# ============================================================
# DONATIONS
# ============================================================

# --- SECTION: Donations List (Public — all members can see) ---

@login_required
def donations_list(request):
    """
    Shows the public donation log.
    All approved members can see this for HOA transparency.
    """
    donations_qs = Donation.objects.all()
    paginator    = Paginator(donations_qs, 10)
    page_obj     = paginator.get_page(request.GET.get('page'))

    return render(request, 'community/donations_list.html', {
        'donations': page_obj,
        'page_obj':  page_obj,
    })




@login_required
def notifications_list(request):
    notifications_qs = Notification.objects.filter(
        recipient=request.user
    ).order_by('-date_created', '-id')

    if request.method == 'POST':
        action = request.POST.get('action')

        if action == 'delete_selected':
            selected_ids = request.POST.getlist('notification_ids')

            if not selected_ids:
                messages.warning(
                    request,
                    'Please select at least one notification.'
                )
            else:
                deleted_count, _ = Notification.objects.filter(
                    recipient=request.user,
                    id__in=selected_ids,
                ).delete()

                if deleted_count:
                    messages.success(
                        request,
                        f'{deleted_count} notification(s) deleted.'
                    )
                else:
                    messages.warning(
                        request,
                        'No selected notifications were found.'
                    )

            return redirect('community:notifications_list')

        elif action == 'mark_all_read':
            notifications_qs.filter(is_read=False).update(is_read=True)
            messages.success(
                request,
                'Notifications marked as read.'
            )
            return redirect('community:notifications_list')

    paginator = Paginator(notifications_qs, 15)
    page_obj = paginator.get_page(request.GET.get('page'))

    return render(request, 'community/notifications_list.html', {
        'notifications': page_obj,
        'page_obj': page_obj,
    })


@login_required
def notification_click(request, notification_id):
    notification = get_object_or_404(
        Notification,
        id=notification_id,
        recipient=request.user
    )

    # Mark this notification as read
    if not notification.is_read:
        notification.is_read = True
        notification.save(update_fields=['is_read'])

    # Go to the notification's destination
    if notification.url:
        return redirect(notification.url)

    return redirect('community:notifications_list')

# --- SECTION: Admin — Log New Donation ---

@admin_required
def admin_donation_create(request):
    """Admin logs a new donation received by the HOA."""
    if request.method == 'POST':
        form = DonationForm(request.POST)
        if form.is_valid():
            donation = form.save(commit=False)
            donation.logged_by = request.user
            donation.save()
            messages.success(request, "Donation logged successfully.")
            return redirect('community:donations_list')
    else:
        form = DonationForm()

    return render(request, 'community/admin_donation_form.html', {
        'form':       form,
        'form_title': 'Log New Donation',
    })


# --- SECTION: Admin — Delete Donation ---

@admin_required
def admin_donation_delete(request, donation_id):
    """Admin deletes a donation record."""
    donation = get_object_or_404(Donation, id=donation_id)
    if request.method == 'POST':
        donation.delete()
        messages.success(request, "Donation record deleted.")
    return redirect('community:donations_list')
