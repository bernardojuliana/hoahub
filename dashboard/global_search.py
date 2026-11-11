"""Permission-aware global search for HOA Hub."""
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.shortcuts import render
from django.urls import reverse

from accounts.models import CustomUser, UserRole
from assets.models import Asset, BorrowRequest
from bookings.models import Amenity, Booking
from community.models import Announcement, Complaint, AnnouncementStatus
from payments.models import Due, Payment
from activity.models import Activity


@login_required
def global_search(request):
    query = request.GET.get('q', '').strip()[:100]
    results = []
    user = request.user
    is_admin = user.role == UserRole.ADMIN

    if query:
        def add(items, kind, url, label_fn, detail_fn=None):
            for obj in items:
                results.append({
                    'kind': kind,
                    'title': label_fn(obj),
                    'detail': detail_fn(obj) if detail_fn else '',
                    'url': url(obj),
                })

        # The member's own profile is a searchable destination, not a separate
        # database record. Only the currently authenticated user's details are used.
        if not is_admin:
            profile_terms = [
                user.get_full_name(), user.username, user.email, user.address,
                user.block, user.lot, user.street, user.contact_number,
                'my profile', 'profile',
            ]
            if any(term and query.casefold() in str(term).casefold() for term in profile_terms):
                profile_detail = ' · '.join(part for part in [
                    user.get_full_name() or user.username,
                    user.address,
                    f'Block {user.block}' if user.block else '',
                    f'Lot {user.lot}' if user.lot else '',
                ] if part)
                results.append({
                    'kind': 'Profile',
                    'title': 'My Profile',
                    'detail': profile_detail or 'View or update your account information',
                    'url': reverse('accounts:profile'),
                })

        if is_admin:
            users = CustomUser.objects.filter(is_deleted=False).filter(
                Q(username__icontains=query) | Q(first_name__icontains=query) |
                Q(last_name__icontains=query) | Q(email__icontains=query) |
                Q(address__icontains=query) | Q(block__icontains=query) |
                Q(lot__icontains=query)
            ).exclude(role=UserRole.ADMIN).distinct()[:8]
            add(users, 'Member', lambda o: reverse('accounts:user_detail', args=[o.pk]),
                lambda o: o.get_full_name() or o.username,
                lambda o: f"{o.get_role_display()} · {o.address or 'No address'}")

        assets = Asset.objects.filter(
            Q(name__icontains=query) | Q(category__icontains=query) |
            Q(description__icontains=query)
        ).distinct()[:8]
        add(assets, 'Asset', lambda o: reverse('assets:admin_asset_list') if is_admin else reverse('assets:asset_list'),
            lambda o: o.name, lambda o: f"{o.get_status_display()} · {o.get_category_display()}")

        amenities = Amenity.objects.filter(is_active=True).filter(
            Q(name__icontains=query) | Q(location__icontains=query) |
            Q(description__icontains=query)
        )[:8]
        add(amenities, 'Facility', lambda o: reverse('bookings:admin_amenity_list') if is_admin else reverse('bookings:amenity_list'),
            lambda o: o.name, lambda o: o.location or 'HOA facility')

        booking_scope = Booking.objects.select_related('member', 'amenity')
        if not is_admin:
            booking_scope = booking_scope.filter(member=user)
        bookings = booking_scope.filter(
            Q(amenity__name__icontains=query) | Q(purpose__icontains=query) |
            Q(member__first_name__icontains=query) | Q(member__last_name__icontains=query)
        ).distinct()[:8]
        add(bookings, 'Booking', lambda o: reverse('bookings:admin_bookings_list') if is_admin else reverse('bookings:my_bookings'),
            lambda o: o.amenity.name, lambda o: f"{o.booking_date} · {o.get_status_display()}")

        borrow_scope = BorrowRequest.objects.select_related('member', 'asset')
        if not is_admin:
            borrow_scope = borrow_scope.filter(member=user)
        borrow_requests = borrow_scope.filter(
            Q(asset__name__icontains=query) | Q(purpose__icontains=query) |
            Q(member__first_name__icontains=query) | Q(member__last_name__icontains=query)
        ).distinct()[:8]
        add(borrow_requests, 'Asset borrowing', lambda o: reverse('assets:admin_borrow_requests') if is_admin else reverse('assets:my_borrow_requests'),
            lambda o: o.asset.name, lambda o: f"{o.borrow_date} · {o.get_status_display()}")

        due_scope = Due.objects.select_related('member')
        if not is_admin:
            due_scope = due_scope.filter(member=user)
        dues = due_scope.filter(
            Q(description__icontains=query) | Q(fee_name__icontains=query) |
            Q(member__first_name__icontains=query) | Q(member__last_name__icontains=query) |
            Q(member__username__icontains=query)
        ).distinct()[:8]
        add(dues, 'Due / HOA fee', lambda o: reverse('payments:admin_dues_list') if is_admin else reverse('payments:my_payments'),
            lambda o: o.description or o.get_due_type_display(),
            lambda o: f"{o.member.get_full_name() or o.member.username} · PHP {o.amount:,.2f}")

        payment_scope = Payment.objects.select_related('member', 'due')
        if not is_admin:
            payment_scope = payment_scope.filter(member=user)
        payments = payment_scope.filter(
            Q(reference_number__icontains=query) | Q(due__description__icontains=query) |
            Q(member__first_name__icontains=query) | Q(member__last_name__icontains=query) |
            Q(member__username__icontains=query)
        ).distinct()[:8]
        add(payments, 'Payment', lambda o: reverse('payments:admin_payments_list') if is_admin else reverse('payments:my_payments'),
            lambda o: o.reference_number or f"Payment #{o.pk}",
            lambda o: f"{o.member.get_full_name() or o.member.username} · PHP {o.amount_paid:,.2f} · {o.get_status_display()}")

        # Allow common member navigation labels to be found even when there
        # are no matching records yet (for example, a new account's activity page).
        if not is_admin:
            member_pages = [
                ('my activities', 'My Activities', 'activity:my_activity'),
                ('my activity', 'My Activities', 'activity:my_activity'),
                ('my payments', 'My Payments', 'payments:my_payments'),
                ('payment history', 'My Payments', 'payments:my_payments'),
                ('my bookings', 'My Bookings', 'bookings:my_bookings'),
                ('my complaints', 'My Complaints', 'community:my_complaints'),
                ('announcements', 'Announcements', 'community:announcements_list'),
            ]
            for phrase, title, route_name in member_pages:
                if query.casefold() in phrase or phrase in query.casefold():
                    results.append({
                        'kind': 'Page',
                        'title': title,
                        'detail': 'Open this section in HOA Hub',
                        'url': reverse(route_name),
                    })
                    break

        # Activity history is always scoped to the signed-in member.
        # Admins can search HOA-wide activity history only if the model view is
        # intended for admins; this global search links admins to the reports area
        # rather than exposing another member's private activity feed.
        if not is_admin:
            activities = Activity.objects.filter(user=user, is_archived=False).filter(
                Q(activity_type__icontains=query) | Q(title__icontains=query) |
                Q(description__icontains=query) | Q(status__icontains=query)
            ).order_by('-created_at')[:8]
            add(activities, 'Activity', lambda o: reverse('activity:my_activity'),
                lambda o: o.title,
                lambda o: f"{o.get_activity_type_display()} · {o.created_at:%b %d, %Y} · {o.status}".strip(' ·'))

        announcement_scope = Announcement.objects.all()
        if not is_admin:
            announcement_scope = announcement_scope.filter(status=AnnouncementStatus.PUBLISHED)
        announcements = announcement_scope.filter(
            Q(title__icontains=query) | Q(content__icontains=query)
        )[:8]
        add(announcements, 'Announcement', lambda o: reverse('community:announcement_detail', args=[o.pk]),
            lambda o: o.title, lambda o: o.get_status_display())

        complaint_scope = Complaint.objects.select_related('submitted_by')
        if not is_admin:
            complaint_scope = complaint_scope.filter(submitted_by=user)
        complaints = complaint_scope.filter(
            Q(subject__icontains=query) | Q(description__icontains=query) |
            Q(submitted_by__first_name__icontains=query) | Q(submitted_by__last_name__icontains=query)
        ).distinct()[:8]
        add(complaints, 'Complaint', lambda o: reverse('community:admin_complaint_update', args=[o.pk]) if is_admin else reverse('community:my_complaints'),
            lambda o: o.subject, lambda o: f"{o.submitted_by.get_full_name() or o.submitted_by.username} · {o.get_status_display()}")

    return render(request, 'dashboard/global_search.html', {
        'query': query,
        'results': results,
        'result_count': len(results),
    })
