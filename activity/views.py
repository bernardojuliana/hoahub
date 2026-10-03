from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import render
from decimal import Decimal

from .models import Activity
from bookings.models import Booking
from payments.models import Due


@login_required
def my_activity(request):
    activity_type = request.GET.get('type', '').upper()

    # Backfill amenity booking refund activities for refunds that were
    # already completed through PayMongo before the Activity record existed.
    refunded_bookings = (
        Booking.objects
        .filter(
            member=request.user,
            deposit_status='RETURNED',
            deposit_returned_at__isnull=False,
        )
        .select_related('amenity')
    )

    for booking in refunded_bookings:

        reference = booking.deposit_return_reference or ''
        method = booking.deposit_return_method or 'PayMongo'

        # CANCELLED = full booking payment
        # APPROVED = security deposit only
        if booking.status == 'CANCELLED':
            refund_amount = Decimal(
                str(booking.total_fee or 0)
            )
            title = 'Booking Payment Refunded'
            refund_label = 'booking payment'
        else:
            refund_amount = Decimal(
                str(booking.amenity.security_deposit or 0)
            )
            title = 'Booking Security Deposit Refunded'
            refund_label = 'security deposit'

        description = (
            f'Your {refund_label} of PHP {refund_amount:,.2f} for '
            f'{booking.amenity.name} on {booking.booking_date} '
            f'({booking.time_range_display()}) was successfully refunded '
            f'through {method}.'
        )

        if reference:
            description += f' Reference: {reference}.'

        exists = Activity.objects.filter(
            user=request.user,
            activity_type='REFUND',
            title=title,
            created_at__gte=booking.deposit_returned_at,
            description__icontains=f'{booking.amenity.name} on {booking.booking_date}',
        ).exists()

        if not exists:
            Activity.objects.create(
                user=request.user,
                activity_type='REFUND',
                title=title,
                description=description,
                status='Refunded',
            )

    # Backfill dues into My Activities
    user_dues = Due.objects.filter(
        member=request.user
    )

    for due in user_dues:
        due_title = f'{due.get_due_type_display()} Due'

        if due.is_paid:
            due_status = 'Paid'
        elif due.is_overdue():
            due_status = 'Overdue'
        else:
            due_status = 'Pending'

        due_description = (
            f'PHP {due.amount:,.2f} due on '
            f'{due.due_date.strftime("%b %d, %Y")}.'
        )

        if due.description:
            due_description += f' {due.description}'

        exists = Activity.objects.filter(
            user=request.user,
            activity_type='DUES',
            title=due_title,
            description__icontains=f'PHP {due.amount:,.2f}',
        ).exists()

        if not exists:
            Activity.objects.create(
                user=request.user,
                activity_type='DUES',
                title=due_title,
                description=due_description,
                status=due_status,
            )
    activities = Activity.objects.filter(
        user=request.user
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
    }

    return render(
        request,
        'activity/my_activity.html',
        context
    )