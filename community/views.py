"""
FILE: community/views.py
WHAT IT IS: Views for the community app
WHAT IT DOES: Handles announcements, complaints, service requests, donations, and notifications
WHY IT EXISTS: Connects the URL routes in urls.py to the models, forms, and templates
"""

from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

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


PAGE_SIZE = 10


def _paginate(request, queryset, param='page'):
    return Paginator(queryset, PAGE_SIZE).get_page(request.GET.get(param))


def _notify(recipient, title, message, url=''):
    Notification.objects.create(
        recipient=recipient,
        title=title[:160],
        message=message,
        url=url,
    )


# =====================================================================
# ANNOUNCEMENTS
# =====================================================================

@login_required
def announcements_list(request):
    qs = Announcement.objects.all()
    # Regular members only see published announcements
    if not request.user.is_staff:
        qs = qs.filter(status=AnnouncementStatus.PUBLISHED)
    return render(request, 'announcements_list.html', {
        'announcements': _paginate(request, qs),
    })


@login_required
def announcement_detail(request, announcement_id):
    qs = Announcement.objects.all()
    if not request.user.is_staff:
        qs = qs.filter(status=AnnouncementStatus.PUBLISHED)
    announcement = get_object_or_404(qs, pk=announcement_id)
    return render(request, 'announcement_detail.html', {
        'announcement': announcement,
    })


@staff_member_required
def admin_announcement_create(request):
    if request.method == 'POST':
        form = AnnouncementForm(request.POST)
        if form.is_valid():
            announcement = form.save(commit=False)
            announcement.posted_by = request.user
            announcement.save()
            return redirect('community:announcements_list')
    else:
        form = AnnouncementForm()

    return render(request, 'announcement_form.html', {
        'form': form,
        'mode': 'create',
    })


@staff_member_required
def admin_announcement_edit(request, announcement_id):
    announcement = get_object_or_404(Announcement, pk=announcement_id)

    if request.method == 'POST':
        form = AnnouncementForm(request.POST, instance=announcement)
        if form.is_valid():
            form.save()
            return redirect('community:announcement_detail', announcement_id=announcement.pk)
    else:
        form = AnnouncementForm(instance=announcement)

    return render(request, 'announcement_form.html', {
        'form': form,
        'mode': 'edit',
        'announcement': announcement,
    })


@staff_member_required
@require_POST
def admin_announcement_delete(request, announcement_id):
    announcement = get_object_or_404(Announcement, pk=announcement_id)
    announcement.delete()
    return redirect('community:announcements_list')


# =====================================================================
# MY COMPLAINTS (member page, complaints only)
# =====================================================================

def _render_my_complaints(request, form):
    qs = Complaint.objects.filter(
        submitted_by=request.user,
        kind=ComplaintKind.COMPLAINT,
    )
    return render(request, 'my_complaints.html', {
        'page_obj': _paginate(request, qs),
        'form': form,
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
        return redirect('community:my_complaints')

    return _render_my_complaints(request, form)


# =====================================================================
# MY SERVICE REQUESTS (member page, requests only)
# =====================================================================

def _render_my_requests(request, form):
    qs = Complaint.objects.filter(
        submitted_by=request.user,
        kind=ComplaintKind.REQUEST,
    )
    return render(request, 'my_requests.html', {
        'page_obj': _paginate(request, qs),
        'form': form,
    })


@login_required
def my_requests(request):
    return _render_my_requests(request, RequestForm())


@login_required
@require_POST
def request_submit(request):
    form = RequestForm(request.POST)
    if form.is_valid():
        req = form.save(commit=False)
        req.submitted_by = request.user
        req.kind = ComplaintKind.REQUEST
        req.category = ''
        req.save()
        return redirect('community:my_requests')

    return _render_my_requests(request, form)


# =====================================================================
# COMPLAINTS & REQUESTS (admin side)
# =====================================================================

@staff_member_required
def admin_complaints_list(request):
    kind = request.GET.get('kind', ComplaintKind.COMPLAINT)
    if kind not in ComplaintKind.values:
        kind = ComplaintKind.COMPLAINT

    status = request.GET.get('status', '')
    qs = Complaint.objects.select_related('submitted_by').filter(kind=kind)
    if status in ComplaintStatus.values:
        qs = qs.filter(status=status)
    else:
        status = ''

    page_obj = _paginate(request, qs)
    return render(request, 'admin_complaints_list.html', {
        'complaints': page_obj,
        'page_obj': page_obj,
        'kind': kind,
        'status_filter': status,
        'status_choices': ComplaintStatus.choices,
    })


@staff_member_required
def admin_complaint_update(request, complaint_id):
    complaint = get_object_or_404(
        Complaint.objects.select_related('submitted_by'), pk=complaint_id
    )

    if request.method == 'POST':
        form = ComplaintUpdateForm(request.POST, instance=complaint)
        if form.is_valid():
            form.save()

            is_request = complaint.kind == ComplaintKind.REQUEST
            label = 'Service request' if is_request else 'Complaint'
            page = 'community:my_requests' if is_request else 'community:my_complaints'
            _notify(
                recipient=complaint.submitted_by,
                title=f'{label} updated',
                message=f'Your {label.lower()} "{complaint.subject}" is now {complaint.get_status_display()}.',
                url=reverse(page),
            )

            return redirect(f"{reverse('community:admin_complaints_list')}?kind={complaint.kind}")
    else:
        form = ComplaintUpdateForm(instance=complaint)

    return render(request, 'admin_complaint_update.html', {
        'complaint': complaint,
        'form': form,
    })


# =====================================================================
# DONATIONS
# =====================================================================

def donations_list(request):
    # Public transparency log
    donations = Donation.objects.all()
    monetary_total = (
        Donation.objects.filter(donation_type=DonationType.MONETARY)
        .aggregate(total=Sum('amount'))['total'] or 0
    )
    return render(request, 'donations_list.html', {
        'donations': _paginate(request, donations),
        'monetary_total': monetary_total,
    })


@staff_member_required
def admin_donation_create(request):
    if request.method == 'POST':
        form = DonationForm(request.POST)
        if form.is_valid():
            donation = form.save(commit=False)
            donation.logged_by = request.user
            donation.save()
            return redirect('community:donations_list')
    else:
        form = DonationForm()

    return render(request, 'donation_form.html', {'form': form})


@staff_member_required
@require_POST
def admin_donation_delete(request, donation_id):
    donation = get_object_or_404(Donation, pk=donation_id)
    donation.delete()
    return redirect('community:donations_list')


# =====================================================================
# NOTIFICATIONS
# =====================================================================

@login_required
def notifications_list(request):
    notifications = Notification.objects.filter(recipient=request.user)
    return render(request, 'notifications_list.html', {
        'notifications': _paginate(request, notifications),
    })


@login_required
def notification_click(request, notification_id):
    notification = get_object_or_404(
        Notification, pk=notification_id, recipient=request.user
    )

    if not notification.is_read:
        notification.is_read = True
        notification.save(update_fields=['is_read'])

    # Only redirect to internal URLs
    if notification.url and url_has_allowed_host_and_scheme(
        notification.url, allowed_hosts={request.get_host()}
    ):
        return redirect(notification.url)

    return redirect('community:notifications_list')