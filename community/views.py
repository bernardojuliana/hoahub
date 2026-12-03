"""
FILE: community/views.py
Corrected version: retains the new Service Request / Complaint separation
while using the original community template paths and admin-role checks.
"""

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from accounts.models import UserRole
from .forms import (
    AnnouncementForm,
    ComplaintForm,
    ComplaintUpdateForm,
    DonationForm,
    RequestForm,
)
from .models import (
    Announcement,
    AnnouncementStatus,
    Complaint,
    ComplaintKind,
    ComplaintStatus,
    Donation,
    DonationType,
    Notification,
)

User = get_user_model()
PAGE_SIZE = 10


def _paginate(request, queryset, param="page"):
    return Paginator(queryset, PAGE_SIZE).get_page(request.GET.get(param))


def _notify(recipient, title, message, url=""):
    Notification.objects.create(
        recipient=recipient,
        title=title[:160],
        message=message,
        url=url,
    )


def admin_required(view_func):
    """Restrict the view to users whose role is ADMIN."""
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect("accounts:login")
        if request.user.role != UserRole.ADMIN:
            messages.error(request, "You do not have permission to access that page.")
            return redirect("dashboard:home")
        return view_func(request, *args, **kwargs)

    wrapper.__name__ = view_func.__name__
    wrapper.__doc__ = view_func.__doc__
    return wrapper


# ---------------------------------------------------------------------
# ANNOUNCEMENTS
# ---------------------------------------------------------------------

@login_required
def announcements_list(request):
    qs = Announcement.objects.all()
    if request.user.role != UserRole.ADMIN:
        qs = qs.filter(status=AnnouncementStatus.PUBLISHED)

    page_obj = _paginate(request, qs)
    return render(request, "community/announcements_list.html", {
        "announcements": page_obj,
        "page_obj": page_obj,
    })


@login_required
def announcement_detail(request, announcement_id):
    qs = Announcement.objects.all()
    if request.user.role != UserRole.ADMIN:
        qs = qs.filter(status=AnnouncementStatus.PUBLISHED)

    announcement = get_object_or_404(qs, pk=announcement_id)
    return render(request, "community/announcement_detail.html", {
        "announcement": announcement,
    })


@admin_required
def admin_announcement_create(request):
    if request.method == "POST":
        form = AnnouncementForm(request.POST)
        if form.is_valid():
            announcement = form.save(commit=False)
            announcement.posted_by = request.user
            announcement.save()
            messages.success(request, f"Announcement '{announcement.title}' saved.")
            return redirect("community:announcements_list")

        messages.error(
            request,
            "The announcement could not be saved. Please check the required fields and try again.",
        )
        return redirect("community:announcements_list")

    form = AnnouncementForm()
    return render(request, "community/admin_announcement_form.html", {
        "form": form,
        "form_title": "Create Announcement",
    })


@admin_required
def admin_announcement_edit(request, announcement_id):
    announcement = get_object_or_404(Announcement, pk=announcement_id)

    if request.method == "POST":
        form = AnnouncementForm(request.POST, instance=announcement)
        if form.is_valid():
            form.save()
            messages.success(request, "Announcement updated.")
            return redirect("community:announcements_list")

        messages.error(
            request,
            "The announcement could not be updated. Please check the required fields and try again.",
        )
        return redirect("community:announcements_list")

    form = AnnouncementForm(instance=announcement)
    return render(request, "community/admin_announcement_form.html", {
        "form": form,
        "form_title": f"Edit: {announcement.title}",
        "announcement": announcement,
    })


@admin_required
@require_POST
def admin_announcement_delete(request, announcement_id):
    announcement = get_object_or_404(Announcement, pk=announcement_id)
    title = announcement.title
    announcement.delete()
    messages.success(request, f"'{title}' has been deleted.")
    return redirect("community:announcements_list")


# ---------------------------------------------------------------------
# MEMBER COMPLAINTS
# ---------------------------------------------------------------------

def _render_my_complaints(request, form):
    qs = Complaint.objects.filter(
        submitted_by=request.user,
        kind=ComplaintKind.COMPLAINT,
    )
    page_obj = _paginate(request, qs)
    return render(request, "community/my_complaints.html", {
        "complaints": page_obj,
        "page_obj": page_obj,
        "form": form,
    })


@login_required
def my_complaints(request):
    return _render_my_complaints(request, ComplaintForm())


@login_required
@require_POST
def complaint_submit(request):
    form = ComplaintForm(request.POST)
    if form.is_valid():
        complaint = form.save(commit=False)
        complaint.submitted_by = request.user
        complaint.kind = ComplaintKind.COMPLAINT
        complaint.save()

        for admin in User.objects.filter(role=UserRole.ADMIN):
            _notify(
                recipient=admin,
                title="New Complaint",
                message=(
                    f'{request.user.get_full_name() or request.user.username} '
                    f'submitted a complaint: "{complaint.subject}".'
                ),
                url=reverse("community:admin_complaints_list"),
            )

        messages.success(request, "Your complaint has been submitted.")
        return redirect("community:my_complaints")

    return _render_my_complaints(request, form)


# ---------------------------------------------------------------------
# MEMBER SERVICE REQUESTS
# ---------------------------------------------------------------------

def _render_my_requests(request, form):
    qs = Complaint.objects.filter(
        submitted_by=request.user,
        kind=ComplaintKind.REQUEST,
    )
    page_obj = _paginate(request, qs)
    return render(request, "community/my_requests.html", {
        "page_obj": page_obj,
        "form": form,
    })


@login_required
def my_requests(request):
    return _render_my_requests(request, RequestForm())


@login_required
@require_POST
def request_submit(request):
    form = RequestForm(request.POST)
    if form.is_valid():
        service_request = form.save(commit=False)
        service_request.submitted_by = request.user
        service_request.kind = ComplaintKind.REQUEST
        service_request.category = ""
        service_request.save()

        for admin in User.objects.filter(role=UserRole.ADMIN):
            _notify(
                recipient=admin,
                title="New Service Request",
                message=(
                    f'{request.user.get_full_name() or request.user.username} '
                    f'submitted a service request: "{service_request.subject}".'
                ),
                url=reverse("community:admin_service_requests_list"),
            )

        messages.success(request, "Your service request has been submitted.")
        return redirect("community:my_requests")

    return _render_my_requests(request, form)


# ---------------------------------------------------------------------
# ADMIN COMPLAINTS AND SERVICE REQUESTS
# ---------------------------------------------------------------------

@admin_required
def admin_complaints_list(request):
    """Admin page showing complaints only."""
    status = request.GET.get("status", "")
    qs = Complaint.objects.select_related("submitted_by").filter(
        kind=ComplaintKind.COMPLAINT
    )

    if status in ComplaintStatus.values:
        qs = qs.filter(status=status)
    else:
        status = ""

    page_obj = _paginate(request, qs)
    return render(request, "community/admin_complaints_list.html", {
        "complaints": page_obj,
        "page_obj": page_obj,
        "kind": ComplaintKind.COMPLAINT,
        "status_filter": status,
        "status_choices": ComplaintStatus.choices,
    })


@admin_required
def admin_service_requests_list(request):
    """Separate admin page showing service requests only."""
    status = request.GET.get("status", "")
    qs = Complaint.objects.select_related("submitted_by").filter(
        kind=ComplaintKind.REQUEST
    )

    if status in ComplaintStatus.values:
        qs = qs.filter(status=status)
    else:
        status = ""

    page_obj = _paginate(request, qs)
    return render(request, "community/admin_service_requests_list.html", {
        "complaints": page_obj,
        "page_obj": page_obj,
        "kind": ComplaintKind.REQUEST,
        "status_filter": status,
        "status_choices": ComplaintStatus.choices,
    })


@admin_required
def admin_complaint_update(request, complaint_id):
    complaint = get_object_or_404(
        Complaint.objects.select_related("submitted_by"),
        pk=complaint_id,
    )

    if request.method == "POST":
        previous_status = complaint.status
        previous_notes = complaint.admin_notes
        form = ComplaintUpdateForm(request.POST, instance=complaint)

        if form.is_valid():
            updated = form.save()
            if (
                previous_status != updated.status
                or previous_notes != updated.admin_notes
            ):
                label = (
                    "service request"
                    if updated.kind == ComplaintKind.REQUEST
                    else "complaint"
                )
                target = (
                    "community:my_requests"
                    if updated.kind == ComplaintKind.REQUEST
                    else "community:my_complaints"
                )
                _notify(
                    recipient=updated.submitted_by,
                    title=f"{label.title()} updated",
                    message=(
                        f'Your {label} "{updated.subject}" is now '
                        f"{updated.get_status_display()}."
                    ),
                    url=reverse(target),
                )

            messages.success(request, "Status updated successfully.")
            admin_list_url = (
                "community:admin_service_requests_list"
                if updated.kind == ComplaintKind.REQUEST
                else "community:admin_complaints_list"
            )
            return redirect(admin_list_url)
    else:
        form = ComplaintUpdateForm(instance=complaint)

    return render(request, "community/admin_complaint_update.html", {
        "complaint": complaint,
        "form": form,
    })


# ---------------------------------------------------------------------
# DONATIONS
# ---------------------------------------------------------------------

@login_required
def donations_list(request):
    donations = Donation.objects.all()
    monetary_total = (
        Donation.objects.filter(donation_type=DonationType.MONETARY)
        .aggregate(total=Sum("amount"))["total"] or 0
    )
    page_obj = _paginate(request, donations)
    return render(request, "community/donations_list.html", {
        "donations": page_obj,
        "page_obj": page_obj,
        "monetary_total": monetary_total,
    })


@admin_required
def admin_donation_create(request):
    if request.method == "POST":
        form = DonationForm(request.POST)
        if form.is_valid():
            donation = form.save(commit=False)
            donation.logged_by = request.user
            donation.save()
            messages.success(request, "Donation logged successfully.")
            return redirect("community:donations_list")
    else:
        form = DonationForm()

    return render(request, "community/admin_donation_form.html", {
        "form": form,
        "form_title": "Log New Donation",
    })


@admin_required
@require_POST
def admin_donation_delete(request, donation_id):
    donation = get_object_or_404(Donation, pk=donation_id)
    donation.delete()
    messages.success(request, "Donation record deleted.")
    return redirect("community:donations_list")


# ---------------------------------------------------------------------
# NOTIFICATIONS
# ---------------------------------------------------------------------

@login_required
def notifications_list(request):
    qs = Notification.objects.filter(recipient=request.user).order_by(
        "-date_created", "-id"
    )

    if request.method == "POST":
        action = request.POST.get("action")

        if action == "delete_selected":
            selected_ids = request.POST.getlist("notification_ids")
            if not selected_ids:
                messages.warning(request, "Please select at least one notification.")
            else:
                deleted_count, _ = Notification.objects.filter(
                    recipient=request.user,
                    id__in=selected_ids,
                ).delete()
                if deleted_count:
                    messages.success(
                        request, f"{deleted_count} notification(s) deleted."
                    )
                else:
                    messages.warning(request, "No selected notifications were found.")
            return redirect("community:notifications_list")

        if action == "mark_all_read":
            qs.filter(is_read=False).update(is_read=True)
            messages.success(request, "Notifications marked as read.")
            return redirect("community:notifications_list")

    page_obj = Paginator(qs, 15).get_page(request.GET.get("page"))
    return render(request, "community/notifications_list.html", {
        "notifications": page_obj,
        "page_obj": page_obj,
    })


@login_required
def notification_click(request, notification_id):
    notification = get_object_or_404(
        Notification,
        pk=notification_id,
        recipient=request.user,
    )

    if not notification.is_read:
        notification.is_read = True
        notification.save(update_fields=["is_read"])

    if notification.url and url_has_allowed_host_and_scheme(
        notification.url,
        allowed_hosts={request.get_host()},
    ):
        return redirect(notification.url)

    return redirect("community:notifications_list")
