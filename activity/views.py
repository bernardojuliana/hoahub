from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import render

from .models import Activity


@login_required
def my_activity(request):
    activity_type = request.GET.get('type', '').upper()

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