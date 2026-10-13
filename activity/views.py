from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import render, redirect
from django.urls import reverse
from decimal import Decimal

from .models import Activity
from bookings.models import Booking
from payments.models import Due


@login_required
def my_activity(request):
    if request.method == 'POST':
        action = request.POST.get('action')
        activity_ids = request.POST.getlist('activity_ids')
        selected_activities = Activity.objects.filter(
            user=request.user,
            id__in=activity_ids,
        )

        if action == 'archive':
            selected_activities.update(is_archived=True)
        elif action == 'restore':
            selected_activities.update(is_archived=False)

        redirect_url = reverse('activity:my_activity')
        query_parts = []
        if request.POST.get('view') == 'archived':
            query_parts.append('view=archived')
        activity_type_post = request.POST.get('type', '').upper()
        if activity_type_post in dict(Activity.ACTIVITY_TYPES):
            query_parts.append(f'type={activity_type_post}')
        if query_parts:
            redirect_url += '?' + '&'.join(query_parts)
        return redirect(redirect_url)

    activity_type = request.GET.get('type', '').upper()
    show_archived = request.GET.get('view') == 'archived'

    # Backfill refund activities without issuing an Activity.exists() query
    # for every booking. Existing refund activities are fetched in one query.
    refunded_bookings = (
        Booking.objects
        .filter(
            member=request.user,
            deposit_status='RETURNED',
            deposit_returned_at__isnull=False,
        )
        .select_related('amenity')
    )

    existing_refunds = {}
    for item in Activity.objects.filter(
        user=request.user,
        activity_type='REFUND',
    ).values('title', 'description', 'created_at'):
        existing_refunds.setdefault(item['title'], []).append(item)

    refunds_to_create = []

    for booking in refunded_bookings:
        reference = booking.deposit_return_reference or ''
        method = booking.deposit_return_method or 'PayMongo'

        # CANCELLED = full booking payment; otherwise security deposit only.
        if booking.status == 'CANCELLED':
            refund_amount = Decimal(str(booking.total_fee or 0))
            title = 'Booking Payment Refunded'
            refund_label = 'booking payment'
        else:
            refund_amount = Decimal(
                str(booking.amenity.security_deposit or 0)
            )
            title = 'Booking Security Deposit Refunded'
            refund_label = 'security deposit'

        booking_marker = f'{booking.amenity.name} on {booking.booking_date}'
        already_exists = any(
            item['created_at'] >= booking.deposit_returned_at
            and booking_marker.lower() in (item['description'] or '').lower()
            for item in existing_refunds.get(title, [])
        )

        if already_exists:
            continue

        description = (
            f'Your {refund_label} of PHP {refund_amount:,.2f} for '
            f'{booking_marker} ({booking.time_range_display()}) was '
            f'successfully refunded through {method}.'
        )
        if reference:
            description += f' Reference: {reference}.'

        refunds_to_create.append(
            Activity(
                user=request.user,
                activity_type='REFUND',
                title=title,
                description=description,
                status='Refunded',
            )
        )

        # Prevent duplicates within this same request if multiple matching
        # booking records are encountered.
        existing_refunds.setdefault(title, []).append({
            'title': title,
            'description': description,
            'created_at': booking.deposit_returned_at,
        })

    if refunds_to_create:
        Activity.objects.bulk_create(refunds_to_create, batch_size=500)

    # Backfill dues without one Activity.exists() query per due.
    user_dues = Due.objects.filter(member=request.user).only(
        'id', 'due_type', 'amount', 'due_date', 'description',
        'is_paid', 'member_id',
    )

    existing_due_activities = Activity.objects.filter(
        user=request.user,
        activity_type='DUES',
    ).values_list('title', 'description')

    existing_due_activities_by_title = {}
    for title, description in existing_due_activities:
        existing_due_activities_by_title.setdefault(title, []).append(description or '')

    dues_to_create = []

    for due in user_dues:
        due_title = f'{due.get_due_type_display()} Due'
        amount_marker = f'PHP {due.amount:,.2f}'

        if any(
            amount_marker in description
            for description in existing_due_activities_by_title.get(due_title, [])
        ):
            continue

        if due.is_paid:
            due_status = 'Paid'
        elif due.is_overdue():
            due_status = 'Overdue'
        else:
            due_status = 'Pending'

        due_description = (
            f'{amount_marker} due on '
            f'{due.due_date.strftime("%b %d, %Y")}.'
        )
        if due.description:
            due_description += f' {due.description}'

        dues_to_create.append(
            Activity(
                user=request.user,
                activity_type='DUES',
                title=due_title,
                description=due_description,
                status=due_status,
            )
        )
        existing_due_activities_by_title.setdefault(due_title, []).append(due_description)

    if dues_to_create:
        Activity.objects.bulk_create(dues_to_create, batch_size=500)

    activities = Activity.objects.filter(
        user=request.user,
        is_archived=show_archived,
    ).order_by('-created_at')

    # Apply category filter
    valid_types = dict(Activity.ACTIVITY_TYPES)

    if activity_type in valid_types:
        activities = activities.filter(
            activity_type=activity_type
        )
    else:
        activity_type = ''

    activity_count = activities.count()

    paginator = Paginator(activities, 10)
    page_obj = paginator.get_page(
        request.GET.get('page')
    )

    context = {
        'activities': page_obj,
        'page_obj': page_obj,
        'activity_types': Activity.ACTIVITY_TYPES,
        'selected_type': activity_type,
        'activity_count': activity_count,
        'show_archived': show_archived,
    }

    return render(
        request,
        'activity/my_activity.html',
        context
    )